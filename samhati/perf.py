"""Performance, found before it ships.

Static smells that cost real time, plus a benchmark harness so a "tweak" can be
proven rather than asserted. Every rule is loop-aware: the same expression is fine
once and quadratic in a loop, and an agent that cannot tell the difference will
"optimise" code that was already fine.

The rules are heuristics with a stated reason. `bench()` is not a heuristic.
"""
from __future__ import annotations

import json
import re
import statistics
import subprocess
import time
from pathlib import Path
from .paths import rel as rel_posix
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

LOW, MEDIUM, HIGH = "low", "medium", "high"
RANK = {LOW: 1, MEDIUM: 2, HIGH: 3}
BASELINE = ".samhati/perf-baseline.json"


class Smell:
    __slots__ = ("rule", "severity", "file", "line", "message", "fix", "evidence", "cost")

    def __init__(self, rule, severity, file, line, message, fix, evidence="", cost=""):
        self.rule = rule
        self.severity = severity
        self.file = file
        self.line = line
        self.message = message
        self.fix = fix
        self.evidence = evidence
        self.cost = cost

    def as_dict(self):
        return {"rule": self.rule, "severity": self.severity, "file": self.file,
                "line": self.line, "message": self.message, "fix": self.fix,
                "evidence": self.evidence, "cost": self.cost}

    def one_line(self):
        return "%s:%d  [%s] %s\n    %s\n    fix: %s" % (
            self.file or "?", self.line, self.severity.upper(), self.message,
            self.evidence.strip()[:140], self.fix)


# (id, severity, languages, regex, message, fix, cost)
LOOP_RULES = [
    ("py-string-concat", MEDIUM, "python", re.compile(r"^\s*([A-Za-z_]\w*)\s*\+=\s*['\"]"),
     "String concatenation inside a loop — fine for a few items, quadratic for thousands",
     "Collect into a list and ''.join(parts) once.", "O(n²) → O(n)"),
    ("py-list-index", HIGH, "python", re.compile(r"\b([A-Za-z_]\w*)\.index\s*\("),
     "list.index() inside a loop scans the list every iteration",
     "Build a dict of value → index once.", "O(n²) → O(n)"),
    ("py-in-list", HIGH, "python", re.compile(r"\bin\s+([A-Za-z_]\w*)\b"),
     "Membership test against a list inside a loop",
     "Use a set (or dict) for the container.", "O(n²) → O(n)"),
    ("py-json-loads", LOW, "python", re.compile(r"json\.loads\s*\("),
     "Parsing JSON inside a loop — usually fine, quadratic if the payload is large",
     "Parse once outside the loop, or stream with ijson.", "avoidable work"),
    ("py-requests-loop", HIGH, "python", re.compile(r"(?:requests|httpx)\.(?:get|post|put|delete)\s*\("),
     "HTTP call inside a loop — sequential network round trips",
     "Batch the endpoints, or fan out with asyncio/ThreadPool.", "latency × n"),
    # `.find(` alone is too generic — `str.find()` is not a query. A dict argument is.
    ("py-orm-loop", HIGH, "python",
     re.compile(r"\.(?:filter|objects\.get|query|find_one)\s*\(|\.find\s*\(\s*\{"),
     "Database call inside a loop — the classic N+1",
     "Fetch in one query (join, prefetch_related, IN clause).", "N+1 queries"),
    ("py-regex-compile", MEDIUM, "python", re.compile(r"re\.compile\s*\("),
     "Regex compiled inside a loop",
     "Compile once at module level.", "repeated parse"),
    ("js-await-loop", HIGH, "javascript", re.compile(r"\bawait\b"),
     "await inside a loop runs sequentially",
     "Collect the promises and Promise.all them.", "latency × n"),
    ("js-query-loop", MEDIUM, "javascript", re.compile(r"document\.querySelector(?:All)?\s*\("),
     "DOM query inside a loop",
     "Query once before the loop and cache the node.", "repeated DOM walk"),
    ("js-fetch-loop", HIGH, "javascript", re.compile(r"\bfetch\s*\("),
     "Network call inside a loop",
     "Batch, or Promise.all the requests.", "latency × n"),
    ("js-push", LOW, "javascript", re.compile(r"\.push\s*\("),
     "push inside a loop — usually map/filter",
     "Consider Array.map / filter.", "readability"),
    ("go-string-concat", HIGH, "go", re.compile(r"^\s*([A-Za-z_]\w*)\s*\+=\s*"),
     "String concatenation inside a loop copies the whole string each time",
     "Use strings.Builder.", "O(n²) → O(n)"),
    ("go-sprintf", MEDIUM, "go", re.compile(r"fmt\.Sprintf\s*\("),
     "fmt.Sprintf inside a loop allocates repeatedly",
     "Use strings.Builder or fmt.Fprintf into a buffer.", "allocation churn"),
    ("rust-clone", MEDIUM, "rust", re.compile(r"\.clone\(\)"),
     ".clone() inside a loop",
     "Borrow, or move out of the collection with into_iter.", "allocation churn"),
    ("java-string-concat", HIGH, "java", re.compile(r"^\s*([A-Za-z_]\w*)\s*\+=\s*"),
     "String concatenation inside a loop",
     "Use StringBuilder.", "O(n²) → O(n)"),
    ("c-strlen-condition", HIGH, "c", re.compile(r"for\s*\([^;]*\bstrlen\s*\("),
     "strlen() in a loop condition is recomputed every iteration",
     "Cache the length in a local.", "O(n²) → O(n)"),
]

# A builtin name can also be a method name: `def open(self, path)` and `self.open(x)` are
# not the builtin. Every rule that matches a bare builtin needs (?<![\w.]) and (?<!def ),
# which is why this appears on each of them rather than in a helper — a regex cannot call
# one.
LINE_RULES = [
    ("py-range-len", LOW, "python", re.compile(r"range\s*\(\s*len\s*\("),
     "range(len(x)) is usually enumerate",
     "for i, item in enumerate(x):", "readability"),
    ("py-open-no-with", MEDIUM, "python", re.compile(r"^(?!\s*with\b)[^#\n]*?(?<![\w.])(?<!def )open\s*\("),
     "open() without a context manager can leak the handle",
     "Use `with open(...) as f:`.", "resource leak"),
    ("py-bare-except", LOW, "python", re.compile(r"^\s*except\s*:"),
     "Bare except swallows everything, including KeyboardInterrupt",
     "Catch the specific exception.", "correctness"),
    ("js-json-clone", MEDIUM, "javascript", re.compile(r"JSON\.parse\s*\(\s*JSON\.stringify\s*\("),
     "JSON round-trip deep clone loses dates, maps and cycles",
     "Use structuredClone().", "correctness + speed"),
    ("sql-select-star", LOW, "*", re.compile(r"(?i)\bSELECT\s+\*\s+FROM\b"),
     "SELECT * reads columns you do not need",
     "Name the columns.", "I/O + memory"),
    # An import inside a function is a deliberate pattern (lazy loading, optional
    # dependencies). Reporting it as a performance smell trains people to ignore the tool,
    # which is worse than not reporting it.
]

# Rules that exist to read string content — SQL lives in strings, so blanking them would
# make the rule useless. Everything else looks at code, not at the words in it.
STRING_OK_RULES = {"sql-select-star", "sql-concat", "sql-fstring", "py-string-concat"}


IGNORE = re.compile(r"samhati:ignore(?:\s+([\w\-, ]+))?")


def _suppressions(lines: List[str]) -> dict:
    """`# samhati:ignore <rule>` covers the next code line, comments and blanks skipped."""
    ignored: dict = {}
    pending = None
    for number, raw in enumerate(lines, 1):
        match = IGNORE.search(raw)
        if match:
            names = {n.strip() for n in (match.group(1) or "").replace(" ", ",").split(",")
                     if n.strip()}
            pending = names or {"*"}
            continue
        stripped = raw.strip()
        if pending is not None and stripped and not stripped.startswith(("#", "//", "*")):
            ignored[number] = pending
            pending = None
    return ignored


def _blank_strings(text: str, suffix: str) -> str:
    """Replace the contents of string literals with spaces, keeping line numbers."""
    if suffix in (".py", ".pyw"):
        import io
        import tokenize
        try:
            pieces, last = [], 0
            for token in tokenize.generate_tokens(io.StringIO(text).readline):
                if token.type in (tokenize.STRING, tokenize.COMMENT):
                    start, end = token.start, token.end
                    lines = text.splitlines(keepends=True)
                    if start[0] == end[0]:
                        offset = sum(len(l) for l in lines[:start[0] - 1]) + start[1]
                        pieces.append(text[last:offset])
                        pieces.append(" " * (end[1] - start[1]))
                        last = offset + (end[1] - start[1])
            pieces.append(text[last:])
            return "".join(pieces)
        except Exception:                                  # noqa: BLE001
            return text
    return re.sub(r'("(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')',
                  lambda m: " " * len(m.group(0)), text)


SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", "build", "target",
             ".venv", "venv", "vendor", "Pods", ".next", "coverage"}


def _indent(line: str) -> int:
    expanded = line.replace("\t", "    ")
    return len(expanded) - len(expanded.lstrip())


LOOP_START = re.compile(r"^\s*(?:for|while)\b|^\s*loop\s*\{")


def scan(root: Optional[Path] = None, langs: Optional[Sequence[str]] = None,
         limit: int = 400, min_severity: str = LOW) -> List[Smell]:
    from . import context, lang as lang_mod
    root = Path(root or Path.cwd())
    want = set(langs) if langs else None
    threshold = RANK.get(min_severity, 1)
    out: List[Smell] = []

    for path in context.walk(root, limit=3000):
        flang = lang_mod.lang_of(path)
        if not flang or (want and flang not in want):
            continue
        # Documentation is not code. A README showing a bad example is teaching, not
        # offending — reporting it teaches people to ignore the report.
        if path.suffix.lower() in (".md", ".mdx", ".rst", ".txt"):
            continue
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(raw.splitlines()) > 8000:
            continue
        rel = rel_posix(path, root)
        lines = raw.splitlines()
        # A rule's own message string is not an offence. Matching is done against code
        # with the string contents blanked, except for the rules that read strings.
        code_lines = _blank_strings(raw, path.suffix.lower()).splitlines()

        loop_stack: List[int] = []
        list_names = set()
        reported: set = set()
        ignored = _suppressions(lines)
        for n, line in enumerate(lines, 1):
            # `line` is what we quote back; `code` is what we match, with strings blanked.
            code = code_lines[n - 1] if n - 1 < len(code_lines) else line
            if not line.strip() or line.lstrip().startswith(("#", "//", "*", "/*")):
                continue
            ind = _indent(line)
            while loop_stack and ind <= loop_stack[-1]:
                loop_stack.pop()
            in_loop = bool(loop_stack)

            for name in re.findall(r"^\s*([A-Za-z_]\w*)\s*=\s*(?:list\(|\[)", line):
                list_names.add(name)

            skip_here = ignored.get(n) or set()
            for rule_id, severity, rule_lang, rx, message, fix, cost in LOOP_RULES:
                if rule_lang not in lang_mod.family(flang):
                    continue
                if "*" in skip_here or rule_id in skip_here:
                    continue
                # a rule that detects the *presence* of a string needs to see it
                m = rx.search(line if rule_id in STRING_OK_RULES else code)
                if not m:
                    continue
                if not in_loop or RANK.get(severity, 0) < threshold:
                    continue
                if rule_id == "py-list-index":
                    if m.group(1) not in list_names:
                        continue
                if rule_id == "py-in-list":
                    if re.match(r"^\s*(?:for|while)\b", line):
                        continue  # the `in` belongs to the loop header, not a lookup
                    for_pos = line.find("for ")
                    if for_pos != -1 and m.start() > for_pos:
                        continue  # a comprehension: `[x for x in items if ...]`
                    target = m.group(1)
                    if target not in list_names:
                        continue
                out.append(Smell(rule_id, severity, rel, n, message, fix, line.strip(), cost))
                if len(out) >= limit:
                    return out

            for rule_id, severity, rule_lang, rx, message, fix, cost in LINE_RULES:
                if rule_lang != "*" and rule_lang not in lang_mod.family(flang):
                    continue
                skip = ignored.get(n)
                if skip and ("*" in skip or rule_id in skip):
                    continue
                target = line if rule_id in STRING_OK_RULES else code
                if RANK.get(severity, 0) >= threshold and rx.search(target):
                    out.append(Smell(rule_id, severity, rel, n, message, fix, line.strip(), cost))
                    if len(out) >= limit:
                        return out

            if LOOP_START.search(code):
                loop_stack.append(ind)
                if (len(loop_stack) >= 2 and "nested-loop" not in reported
                        and RANK.get(MEDIUM, 0) >= threshold):
                    out.append(Smell("nested-loop", LOW, rel, n,
                                     "Nested loop — check whether the inner one can be a lookup",
                                     "Build a dict/set from the inner collection once.",
                                     line.strip(), "O(n²) or worse"))
                    reported.add("nested-loop")
    return out


def report(smells: Sequence[Smell], limit: int = 30) -> str:
    if not smells:
        return "no performance smells found"
    counts = {HIGH: 0, MEDIUM: 0, LOW: 0}
    for s in smells:
        counts[s.severity] = counts.get(s.severity, 0) + 1
    rows = ["%d smell(s): %d high, %d medium, %d low" % (
        len(smells), counts[HIGH], counts[MEDIUM], counts[LOW])]
    # A summary by rule first: 40 hits of one rule is one decision, not forty.
    per_rule: Dict[str, int] = {}
    for s in smells:
        per_rule[s.rule] = per_rule.get(s.rule, 0) + 1
    rows.append("by rule: " + ", ".join("%s x%d" % (k, v) for k, v in
                                        sorted(per_rule.items(), key=lambda kv: -kv[1])[:12]))
    rows.append("")
    ordered = sorted(smells, key=lambda s: (-RANK.get(s.severity, 0), s.file, s.line))
    seen_rules: Dict[str, int] = {}
    shown = 0
    for s in ordered:
        if shown >= limit:
            break
        if seen_rules.get(s.rule, 0) >= 3:
            continue          # three examples of a rule is enough to act on
        seen_rules[s.rule] = seen_rules.get(s.rule, 0) + 1
        rows.append(s.one_line())
        shown += 1
    if len(ordered) > shown:
        rows.append("... and %d more (raise --limit to see them)" % (len(ordered) - shown))
    rows += ["", "Heuristics, loop-aware. A hit is a question, not a verdict — measure before you change."]
    return "\n".join(rows)


# ---------------------------------------------------------------------------
# measurement
# ---------------------------------------------------------------------------
def bench(cmd: str, root: Optional[Path] = None, runs: int = 3,
          timeout: int = 300, label: Optional[str] = None) -> Dict[str, object]:
    """Time a command properly: warm-up, then median of `runs`, compared to a baseline.

    A single timing is noise. This takes a warm-up run, N measured runs, and keeps
    the median, then reports the change against `.samhati/perf-baseline.json` if one
    exists — which is the only way an "optimisation" earns the word.
    """
    root = Path(root or Path.cwd())
    times: List[float] = []
    codes: List[int] = []
    try:
        # samhati:ignore py-shell-true — warm-up run of the same user-supplied benchmark command
        subprocess.run(cmd, shell=True, cwd=str(root), capture_output=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        pass
    for _ in range(max(1, runs)):
        start = time.perf_counter()
        try:
            # samhati:ignore py-shell-true — runs a benchmark command the user supplied explicitly
            proc = subprocess.run(cmd, shell=True, cwd=str(root), capture_output=True, timeout=timeout)
            codes.append(proc.returncode)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "timed out after %ds" % timeout, "command": cmd}
        except OSError as e:
            return {"ok": False, "error": str(e), "command": cmd}
        times.append(time.perf_counter() - start)

    median = statistics.median(times)
    result: Dict[str, object] = {
        "ok": all(c == 0 for c in codes),
        "command": cmd,
        "runs": len(times),
        "median_s": round(median, 4),
        "min_s": round(min(times), 4),
        "max_s": round(max(times), 4),
        "spread_pct": round((max(times) - min(times)) / median * 100, 1) if median else 0,
        "label": label or cmd,
    }
    baseline = _load_baseline(root)
    if baseline:
        prev = baseline.get("median_s")
        if isinstance(prev, (int, float)) and prev > 0:
            delta = (median - prev) / prev * 100
            result["baseline_s"] = prev
            result["delta_pct"] = round(delta, 1)
            result["verdict"] = ("faster" if delta < -3 else
                                 "slower" if delta > 3 else "unchanged")
    return result


def save_baseline(result: Dict[str, object], root: Optional[Path] = None) -> Path:
    root = Path(root or Path.cwd())
    path = root / BASELINE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return path


def _load_baseline(root: Path) -> Optional[dict]:
    try:
        return json.loads((Path(root) / BASELINE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def format_bench(result: Dict[str, object]) -> str:
    if not result.get("ok") and result.get("error"):
        return "benchmark failed: %s" % result["error"]
    rows = ["%s" % result["command"],
            "  median %.3fs  (min %.3fs, max %.3fs, %d runs, spread %.1f%%)" % (
                result["median_s"], result["min_s"], result["max_s"],
                result["runs"], result["spread_pct"])]
    if "delta_pct" in result:
        rows.append("  vs baseline %.3fs: %+.1f%% — %s" % (
            result["baseline_s"], result["delta_pct"], result["verdict"]))
    else:
        rows.append("  no baseline yet — record one with --save-baseline")
    return "\n".join(rows)


def to_json(smells: Sequence[Smell]) -> str:
    return json.dumps([s.as_dict() for s in smells], indent=2)
