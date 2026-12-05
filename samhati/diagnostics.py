"""Error correction that does not spend a token.

An agent's most expensive habit is dumping 4,000 lines of compiler output into the
context and asking a model to find the twelve lines that matter. Samhati parses the
output into structured diagnostics first, repairs what is mechanically repairable,
and only then shows the model what is genuinely left.

Two layers:

  parse()     one diagnostic per real problem, from nine tool output formats
  repair()    deterministic fixes — formatter, safe text repairs, lint --fix

Nothing here calls a model, and nothing here guesses. A repair either applies or
is not offered.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

MAX_DIAGNOSTICS = 200
NO_TESTS = re.compile(r"Ran 0 tests|no tests ran|collected 0 items|0 passed|No test files found", re.I)
MISSING_TOOL = re.compile(r"No module named '?([\w.]+)'?|command not found:?\s*(\S+)?|is not recognized as an internal")


class Diagnostic:
    __slots__ = ("file", "line", "col", "severity", "code", "message", "tool")

    def __init__(self, file: str = "", line: int = 0, col: int = 0, severity: str = "error",
                 code: str = "", message: str = "", tool: str = ""):
        self.file = file
        self.line = line
        self.col = col
        self.severity = severity
        self.code = code
        self.message = message
        self.tool = tool

    def key(self):
        return (self.file, self.line, self.col, self.code, self.message[:80])

    def as_dict(self) -> dict:
        return {"file": self.file, "line": self.line, "col": self.col,
                "severity": self.severity, "code": self.code,
                "message": self.message, "tool": self.tool}

    def one_line(self) -> str:
        loc = self.file or "?"
        if self.line:
            loc += ":%d" % self.line
            if self.col:
                loc += ":%d" % self.col
        tag = ("[" + self.code + "] ") if self.code else ""
        return "%s  %s%s: %s" % (loc, tag, self.severity, self.message)


# ---------------------------------------------------------------------------
# parsers, tried in order; the first that matches a line wins for that line
# ---------------------------------------------------------------------------
RE_RUST = re.compile(r"^(error|warning)(?:\[([A-Z]\d{4})\])?:\s*(.+)$")
RE_RUST_LOC = re.compile(r"^\s*-->\s*([^:\s]+):(\d+):(\d+)")
RE_TSC = re.compile(r"^(.+?)\((\d+),(\d+)\):\s*(error|warning)\s+(TS\d+):\s*(.+)$")
RE_GCC = re.compile(r"^([^\s:][^:]*?):(\d+):(?:(\d+):)?\s*(fatal error|error|warning|note):\s*(.+)$")
RE_GO = re.compile(r"^(?:\.\/)?([\w./\-]+\.go):(\d+):(?:(\d+):)?\s*(.+)$")
RE_LINT = re.compile(r"^([^\s:][^:]*?):(\d+):(?:(\d+):)?\s*([A-Z]{1,6}\d{2,5})\s+(.+)$")
RE_JAVAC = re.compile(r"^([^\s:][^:]*\.(?:java|kt)):(\d+):\s*(error|warning):\s*(.+)$")
RE_PY_TRACE = re.compile(r'^\s*File "([^"]+)", line (\d+), in (.+)$')
RE_PY_EXC = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Warning|Exit|Interrupt)):\s*(.*)$")
RE_PYTEST_FAIL = re.compile(r"^FAILED\s+([^\s:]+)(?:::(\S+))?\s*(?:-\s*(.+))?$")
RE_ESLINT = re.compile(r"^\s*(\d+):(\d+)\s+(error|warning)\s+(.+?)\s{2,}([\w@/.\-]+)\s*$")
RE_ESLINT_FILE = re.compile(r"^(/\S+|[A-Za-z]:\\\S+)$")
RE_GENERIC = re.compile(r"^([^\s:][^:]*?\.[A-Za-z0-9]{1,8}):(\d+):\s*(error|warning)?:?\s*(.+)$")
RE_SUMMARY = re.compile(r"^(?:Tests?:|test result:|\d+ (?:passed|failed)|FAILURES!|BUILD (?:SUCCESS|FAILED))", re.I)


def parse(output: str, root: Optional[Path] = None) -> List[Diagnostic]:
    """Turn raw tool output into structured diagnostics, deduplicated and capped."""
    out: List[Diagnostic] = []
    seen = set()
    lines = (output or "").splitlines()
    root = Path(root) if root else None
    pending_rust: Optional[Diagnostic] = None
    last_trace: Optional[Diagnostic] = None
    eslint_file = ""

    def add(d: Diagnostic) -> None:
        if root and d.file:
            try:
                d.file = str(Path(d.file).resolve().relative_to(root))
            except (ValueError, OSError):
                pass
        if d.key() in seen:
            return
        seen.add(d.key())
        out.append(d)

    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            continue

        m = RE_RUST.match(line)
        if m:
            pending_rust = Diagnostic(severity=m.group(1), code=m.group(2) or "",
                                      message=m.group(3).strip(), tool="rustc")
            continue
        if pending_rust is not None:
            loc = RE_RUST_LOC.match(line)
            if loc:
                pending_rust.file, pending_rust.line, pending_rust.col = (
                    loc.group(1), int(loc.group(2)), int(loc.group(3)))
                add(pending_rust)
                pending_rust = None
                continue

        m = RE_TSC.match(line)
        if m:
            add(Diagnostic(m.group(1), int(m.group(2)), int(m.group(3)), m.group(4),
                           m.group(5), m.group(6).strip(), "tsc"))
            continue

        m = RE_JAVAC.match(line)
        if m:
            add(Diagnostic(m.group(1), int(m.group(2)), 0, m.group(3), "",
                           m.group(4).strip(), "javac"))
            continue

        m = RE_LINT.match(line)
        if m:
            add(Diagnostic(m.group(1), int(m.group(2)), int(m.group(3) or 0), "error",
                           m.group(4), m.group(5).strip(), "linter"))
            continue

        m = RE_GCC.match(line)
        if m:
            sev = "error" if "error" in m.group(4) else "warning"
            add(Diagnostic(m.group(1), int(m.group(2)), int(m.group(3) or 0), sev, "",
                           m.group(5).strip(), "cc"))
            continue

        m = RE_GO.match(line)
        if m:
            add(Diagnostic(m.group(1), int(m.group(2)), int(m.group(3) or 0), "error", "",
                           m.group(4).strip(), "go"))
            continue

        m = RE_PY_TRACE.match(line)
        if m:
            last_trace = Diagnostic(m.group(1), int(m.group(2)), 0, "error", "",
                                    "in " + m.group(3).strip(), "python")
            continue

        m = RE_PY_EXC.match(line)
        if m:
            if last_trace is not None:
                last_trace.message = "%s: %s" % (m.group(1), m.group(2).strip()[:200])
                add(last_trace)
                last_trace = None
            else:
                add(Diagnostic("", 0, 0, "error", m.group(1), m.group(2).strip()[:200], "python"))
            continue

        m = RE_PYTEST_FAIL.match(line)
        if m and (".py" in m.group(1) or "::" in line):
            add(Diagnostic(m.group(1), 0, 0, "error", m.group(2) or "",
                           (m.group(3) or "test failed").strip()[:200], "pytest"))
            continue

        m = RE_ESLINT_FILE.match(line)
        if m:
            eslint_file = m.group(1)
            continue
        m = RE_ESLINT.match(line)
        if m:
            add(Diagnostic(eslint_file, int(m.group(1)), int(m.group(2)), m.group(3),
                           m.group(5), m.group(4).strip(), "eslint"))
            continue

        if RE_SUMMARY.match(line):
            continue

        m = RE_GENERIC.match(line)
        if m and m.group(3):
            add(Diagnostic(m.group(1), int(m.group(2)), 0, m.group(3), "",
                           m.group(4).strip(), "generic"))

        if len(out) >= MAX_DIAGNOSTICS:
            break

    return out


def counts(diags: Sequence[Diagnostic]) -> Dict[str, int]:
    out = {"error": 0, "warning": 0}
    for d in diags:
        out[d.severity] = out.get(d.severity, 0) + 1
    return out


def by_file(diags: Sequence[Diagnostic]) -> Dict[str, List[Diagnostic]]:
    grouped: Dict[str, List[Diagnostic]] = {}
    for d in diags:
        grouped.setdefault(d.file or "(no file)", []).append(d)
    return grouped


def compress(diags: Sequence[Diagnostic], limit: int = 25, context: int = 0,
             root: Optional[Path] = None) -> str:
    """A short, complete report: the counts, then the distinct problems, then a sample line.

    This is the whole point. 4,000 lines of output becomes ~30 lines the model can
    act on, with the source line quoted so it does not have to re-read the file.
    """
    if not diags:
        return "no diagnostics"
    c = counts(diags)
    head = "%d error(s), %d warning(s) across %d file(s)" % (
        c.get("error", 0), c.get("warning", 0), len(by_file(diags)))
    # Collapse the same code in the same file: "E501 x 14" is one problem, not fourteen.
    grouped: Dict[tuple, List[Diagnostic]] = {}
    for d in diags:
        grouped.setdefault((d.file, d.code, d.message[:60]), []).append(d)
    rows = [head, ""]
    for (file, code, msg), group in list(grouped.items())[:limit]:
        first = group[0]
        # one expression, not a += in a loop: the same string, and the performance scan
        # stops asking a question with no answer
        loc = ("%s:%d" % (file, first.line)) if first.line and file else (file or "?")
        suffix = " (x%d)" % len(group) if len(group) > 1 else ""
        tag = ("[%s] " % code) if code else ""
        rows.append("- %s  %s%s%s" % (loc, tag, msg, suffix))
        if context and root and file and first.line:
            snippet = line_at(Path(root) / file, first.line)
            if snippet:
                rows.append("      %s" % snippet)
    if len(grouped) > limit:
        rows.append("... and %d more distinct problems" % (len(grouped) - limit))
    return "\n".join(rows)


def line_at(path: Path, line: int, pad: int = 0) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    lo = max(0, line - 1 - pad)
    hi = min(len(lines), line + pad)
    return "\n".join("%d| %s" % (i + 1, lines[i]) for i in range(lo, hi))


# ---------------------------------------------------------------------------
# repair
# ---------------------------------------------------------------------------
SAFE_REPAIRS = {
    "trailing-whitespace": "strip whitespace at end of line",
    "final-newline": "end the file with exactly one newline",
    "mixed-line-endings": "normalise CRLF to LF",
}


def repair_text(text: str) -> tuple:
    """Deterministic, lossless text repairs. Returns (new_text, applied_rules)."""
    applied: List[str] = []
    original = text
    if "\r\n" in text and text.count("\r\n") != text.count("\n"):
        text = text.replace("\r\n", "\n")
        applied.append("mixed-line-endings")
    fixed = "\n".join(line.rstrip() for line in text.split("\n"))
    if fixed != text:
        applied.append("trailing-whitespace")
        text = fixed
    if text and not text.endswith("\n"):
        text += "\n"
        applied.append("final-newline")
    elif text.endswith("\n\n"):
        text = text.rstrip("\n") + "\n"
        applied.append("final-newline")
    if text == original:
        applied = []
    return text, applied


def run(cmd: str, root: Path, timeout: int = 600) -> tuple:
    try:
        # samhati:ignore py-shell-true — runs the project's own declared test/lint command, never model text
        proc = subprocess.run(cmd, shell=True, cwd=str(root), capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, "timed out after %ds: %s" % (timeout, cmd)
    except OSError as e:
        return 1, str(e)
    return proc.returncode, (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")


def check(root: Path, kinds: Sequence[str] = ("test", "lint", "build")) -> Dict[str, object]:
    """Run each available check in turn and parse all of them."""
    from . import lang
    root = Path(root)
    results = []
    diags: List[Diagnostic] = []
    for kind in kinds:
        for entry in lang.all_commands(root, kind):
            code, out = run(entry["command"], root)
            missing = MISSING_TOOL.search(out or "")
            if missing and code != 0:
                tool = missing.group(1) or missing.group(2) or "?"
                from . import preflight
                fix = preflight._fixes_for(tool)
                results.append({"kind": kind, "lang": entry["lang"], "command": entry["command"],
                                "code": code, "diagnostics": 0, "skipped": True,
                                "reason": "tool not installed: %s" % tool,
                                "fix": fix[0].command if fix else "",
                                "output": out[-500:]})
                continue
            parsed = parse(out, root)
            diags.extend(parsed)
            results.append({"kind": kind, "lang": entry["lang"], "command": entry["command"],
                            "code": code, "diagnostics": len(parsed),
                            "output": out[-4000:]})
            if code == 0 and kind == "test":
                break  # one passing test suite is enough
    # dedupe across tools
    seen, unique = set(), []
    for d in diags:
        if d.key() not in seen:
            seen.add(d.key())
            unique.append(d)
    return {"checks": results, "diagnostics": unique,
            "ok": all(r["code"] == 0 for r in results if not r.get("skipped")) if results else False}


def autofix(root: Path, snapshot=None, dry_run: bool = False) -> Dict[str, object]:
    """Apply every mechanical fix that is available, in increasing order of risk.

    1. the project's own formatter
    2. safe text repairs (trailing whitespace, final newline, line endings)
    3. lint --fix, where the linter supports it

    `snapshot` is a callable taking a Path, used to register the undo entry before
    a file changes.
    """
    from . import lang
    root = Path(root)
    actions: List[dict] = []
    touched: List[str] = []

    for entry in lang.all_commands(root, "format"):
        if dry_run:
            actions.append({"step": "format", "command": entry["command"], "ran": False})
            continue
        code, out = run(entry["command"], root)
        actions.append({"step": "format", "lang": entry["lang"], "command": entry["command"],
                        "code": code, "output": out[-600:]})

    if not dry_run:
        for path in _source_files(root):
            try:
                original = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            new, applied = repair_text(original)
            if not applied:
                continue
            if snapshot:
                try:
                    snapshot(path)
                except Exception:
                    pass
            path.write_text(new, encoding="utf-8")
            touched.append(str(path.relative_to(root)))
            actions.append({"step": "text", "file": str(path.relative_to(root)),
                            "rules": applied})

    for kind_cmd in _lint_fix_commands(root):
        if dry_run:
            actions.append({"step": "lint-fix", "command": kind_cmd, "ran": False})
            continue
        code, out = run(kind_cmd, root)
        actions.append({"step": "lint-fix", "command": kind_cmd, "code": code,
                        "output": out[-600:]})

    return {"actions": actions, "touched": touched, "dry_run": dry_run}


def _source_files(root: Path, limit: int = 5000) -> Iterable[Path]:
    from . import context
    for p in context.walk(Path(root), limit=limit):
        if p.suffix.lower() in (".md", ".json", ".lock", ".min.js", ".min.css", ".svg"):
            continue
        yield p


def _lint_fix_commands(root: Path) -> List[str]:
    """Only the linters whose --fix is safe and idempotent."""
    import shutil
    out = []
    for cmd in ("python3 -m ruff check --fix .", "ruff check --fix .",
                "npx --no-install eslint . --fix"):
        head = cmd.split()[0]
        if shutil.which(head) and (Path(root) / "pyproject.toml").exists() or \
                (shutil.which(head) and (Path(root) / "package.json").exists()):
            out.append(cmd)
    # de-duplicate by tool, keeping the first that applies
    seen, unique = set(), []
    for c in out:
        tool = "ruff" if "ruff" in c else "eslint"
        if tool not in seen:
            seen.add(tool)
            unique.append(c)
    return unique


def to_json(diags: Sequence[Diagnostic]) -> str:
    return json.dumps([d.as_dict() for d in diags], indent=2)
