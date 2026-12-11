"""The tool surface: typed, tiered, and small enough to audit.

Every tool declares a JSON schema (so any model can call it), a risk tier (so
the gate knows what it is letting through), and a function. Nothing here trusts
its arguments: paths are resolved and confined to the project root, output is
truncated, and timeouts are enforced.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import audit as audit_mod
from . import context, diagnostics, impact as impact_mod, lang, perf as perf_mod, risk
from . import codemode, lsp as lsp_mod, pixels as pixels_mod, problems
from . import reverse as reverse_mod, webclone
from .gates import DESTRUCTIVE, EXEC, READ, WRITE, Denied
from .vendor import mask_cmd

MAX_OUTPUT = 20000
MAX_READ_LINES = 2000

VERIFY_CANDIDATES = [
    ("pytest.ini", ["python3", "-m", "pytest", "-q"]),
    ("pyproject.toml", ["python3", "-m", "pytest", "-q"]),
    ("Cargo.toml", ["cargo", "test", "--quiet"]),
    ("go.mod", ["go", "test", "./..."]),
    ("package.json", ["npm", "test", "--silent"]),
    ("Makefile", ["make", "test"]),
]


class ToolError(RuntimeError):
    pass


class Tool:
    def __init__(self, name: str, description: str, parameters: dict, tier: str,
                 fn: Callable[["ToolContext", dict], str]):
        self.name = name
        self.description = description
        self.parameters = parameters
        self.tier = tier
        self.fn = fn

    def schema(self) -> dict:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


def _obj(props: Dict[str, dict], required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": props, "required": required or [],
            "additionalProperties": False}


S = {"type": "string"}
I = {"type": "integer"}


class ToolContext:
    """Everything a tool is allowed to touch, in one object."""

    def __init__(self, root: Path, gate, undo, session, index: Optional[context.RepoIndex] = None,
                 skills=None, allow_outside: bool = False, catalogue=None):
        self.root = Path(root).resolve()
        self.gate = gate
        self.undo = undo
        self.session = session
        self.index = index
        self.skills = skills
        self.catalogue = catalogue
        self.allow_outside = allow_outside
        self.todos: List[Dict[str, str]] = []

    def path(self, raw: str) -> Path:
        p = Path(os.path.expanduser(str(raw)))
        if not p.is_absolute():
            p = self.root / p
        try:
            resolved = p.resolve()
        except OSError:
            resolved = p
        if not self.allow_outside:
            try:
                resolved.relative_to(self.root)
            except ValueError:
                raise ToolError("path escapes the project root: %s" % raw)
        return resolved

    def rel(self, p: Path) -> str:
        try:
            return str(Path(p).resolve().relative_to(self.root))
        except ValueError:
            return str(p)


# ---------------------------------------------------------------------------
# file tools
# ---------------------------------------------------------------------------
def _read_file(ctx: ToolContext, a: dict) -> str:
    p = ctx.path(a["path"])
    if not p.is_file():
        near = [x for x in (ctx.index.files if ctx.index and ctx.index.built else []) if Path(x).name == p.name][:5]
        hint = (" Did you mean: " + ", ".join(near)) if near else ""
        return "ERROR: no such file: %s.%s" % (a["path"], hint)
    start = max(1, int(a.get("start_line") or 1))
    end = int(a.get("end_line") or 0)
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return "ERROR: %s" % e
    if end <= 0:
        end = min(len(lines), start + MAX_READ_LINES - 1)
    chunk = lines[start - 1:end]
    body = "\n".join("%5d| %s" % (start + i, line) for i, line in enumerate(chunk))
    more = "" if end >= len(lines) else "\n[... %d more lines]" % (len(lines) - end)
    return body + more


def _write_file(ctx: ToolContext, a: dict) -> str:
    p = ctx.path(a["path"])
    content = a.get("content") or ""
    ctx.gate.check(WRITE, "write %s (%d bytes)" % (ctx.rel(p), len(content)))
    if p.exists() and p.is_file():
        old = p.read_text(encoding="utf-8", errors="replace")
        if old == content:
            return "unchanged: %s" % ctx.rel(p)
    ctx.undo.snapshot(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    ctx.session.writes += 1
    ctx.session.event("write", path=ctx.rel(p), bytes=len(content))
    return "wrote %s (%d bytes)" % (ctx.rel(p), len(content))


def _edit_file(ctx: ToolContext, a: dict) -> str:
    p = ctx.path(a["path"])
    if not p.is_file():
        return "ERROR: no such file: %s" % a["path"]
    old = p.read_text(encoding="utf-8", errors="replace")
    find, repl = a.get("old_string") or "", a.get("new_string") or ""
    if not find:
        return "ERROR: old_string is required"
    count = old.count(find)
    if count == 0:
        return "ERROR: old_string not found in %s. Read the file and copy the exact text." % a["path"]
    if count > 1 and not a.get("replace_all"):
        return "ERROR: old_string appears %d times; add more context or set replace_all" % count
    new = old.replace(find, repl) if a.get("replace_all") else old.replace(find, repl, 1)
    ctx.gate.check(WRITE, "edit %s" % ctx.rel(p))
    ctx.undo.snapshot(p)
    p.write_text(new, encoding="utf-8")
    ctx.session.writes += 1
    ctx.session.event("edit", path=ctx.rel(p), replaced=count if a.get("replace_all") else 1)
    return "edited %s (%d replacement%s)" % (ctx.rel(p), count if a.get("replace_all") else 1,
                                             "s" if count > 1 else "")


def _list_dir(ctx: ToolContext, a: dict) -> str:
    p = ctx.path(a.get("path") or ".")
    if not p.is_dir():
        return "ERROR: not a directory: %s" % a.get("path")
    rows = []
    for child in sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name)):
        if child.name in context.SKIP_DIRS:
            continue
        size = ""
        if child.is_file():
            try:
                size = " %d B" % child.stat().st_size
            except OSError:
                pass
        rows.append("%s%s%s" % (child.name + ("/" if child.is_dir() else ""), size,
                                "" ))
        if len(rows) >= 300:
            rows.append("[... truncated]")
            break
    return "\n".join(rows) or "(empty)"


def _glob(ctx: ToolContext, a: dict) -> str:
    pattern = a["pattern"]
    base = ctx.path(a.get("path") or ".")
    hits = []
    for p in base.rglob("*"):
        if any(part in context.SKIP_DIRS for part in p.parts):
            continue
        if p.is_file() and (fnmatch.fnmatch(p.name, pattern) or fnmatch.fnmatch(str(p), pattern)
                            or fnmatch.fnmatch(ctx.rel(p), pattern)):
            hits.append(ctx.rel(p))
        if len(hits) >= 200:
            break
    return "\n".join(sorted(hits)) or "no matches for %s" % pattern


def _grep(ctx: ToolContext, a: dict) -> str:
    pat = a["pattern"]
    try:
        rx = re.compile(pat, re.I if a.get("ignore_case") else 0)
    except re.error as e:
        return "ERROR: bad regex: %s" % e
    base = ctx.path(a.get("path") or ".")
    limit = int(a.get("max_results") or 60)
    out = []
    files = [base] if base.is_file() else context.walk(base, limit=4000)
    for f in files:
        try:
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    out.append("%s:%d: %s" % (ctx.rel(f), n, line.strip()[:200]))
                    if len(out) >= limit:
                        return "\n".join(out) + "\n[... more matches]"
        except OSError:
            continue
    return "\n".join(out) or "no matches for %s" % pat


# ---------------------------------------------------------------------------
# shell and git
# ---------------------------------------------------------------------------
def _run_shell(ctx: ToolContext, a: dict) -> str:
    cmd = (a.get("command") or "").strip()
    if not cmd:
        return "ERROR: command is required"
    timeout = min(int(a.get("timeout") or 120), 600)
    verdict = risk.classify(cmd, cwd=ctx.root, deny_paths=getattr(ctx.gate, "deny_paths", ()))
    ctx.gate.check(EXEC, "run: %s" % mask_cmd(cmd)[:160], {"command": cmd})
    ctx.session.tool_calls += 0
    try:
        # samhati:ignore py-shell-true — command is classified by risk.classify and passed through the exec gate first
        proc = subprocess.run(cmd, shell=True, cwd=str(ctx.root), capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "ERROR: timed out after %ds: %s" % (timeout, cmd)
    out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    out = out.strip()
    if len(out) > MAX_OUTPUT:
        out = out[:MAX_OUTPUT] + "\n[... truncated %d chars]" % (len(out) - MAX_OUTPUT)
    ctx.session.event("shell", command=mask_cmd(cmd)[:200], code=proc.returncode, risk=verdict["level"])
    return "exit %d (risk %s)\n%s" % (proc.returncode, verdict["level"], out or "(no output)")


def _git(ctx: ToolContext, a: dict) -> str:
    action = (a.get("action") or "status").lower()
    extra = (a.get("args") or "").strip()
    allowed = {"status", "diff", "log", "show", "add", "commit", "branch", "stash", "restore"}
    if action not in allowed:
        return "ERROR: action must be one of %s" % ", ".join(sorted(allowed))
    if action in ("commit", "add", "restore", "stash"):
        ctx.gate.check(WRITE, "git %s %s" % (action, extra))
    cmds = {
        "status": "git status --short --branch",
        "diff": "git diff " + extra,
        "log": "git log --oneline -20 " + extra,
        "show": "git show --stat " + extra,
        "add": "git add " + (extra or "-A"),
        "commit": "git commit -m " + json.dumps(extra or "samhati: checkpoint"),
        "branch": "git branch --show-current",
        "stash": "git stash " + extra,
        "restore": "git restore " + extra,
    }
    return _run_shell(ctx, {"command": cmds[action], "timeout": 60})


# ---------------------------------------------------------------------------
# knowledge tools
# ---------------------------------------------------------------------------
def _search_code(ctx: ToolContext, a: dict) -> str:
    if ctx.index is None:
        return "ERROR: no index"
    hits = ctx.index.search(a["query"], k=int(a.get("k") or 8))
    if not hits:
        return "no matches for %s" % a["query"]
    return "\n".join("%s  (score %s)%s" % (
        h["path"], h["score"],
        ("\n    " + ", ".join(h["symbols"])) if h["symbols"] else "") for h in hits)


def _repo_map(ctx: ToolContext, a: dict) -> str:
    if ctx.index is None:
        return "ERROR: no index"
    text = ctx.index.outline(limit_files=int(a.get("limit") or 40))
    return text or "(no symbols found)"


def _code_graph(ctx: ToolContext, a: dict) -> str:
    """Ask an external code graph about this repository.

    WHY THIS IS A TOOL AND NOT A BUILT-IN. Samhati's own `repo_map` is an outline:
    symbols per file, cheap to build, no cross-references. A caller graph — who calls
    this function, what breaks if I change it, what was decided about this file — needs
    an index that survives edits, and that is a different program's job. Graphicle
    (graphicle-ai/graphicle) builds one and answers over JSON.

    THE RULE THIS TOOL KEEPS. It never pretends the graph exists. No binary means a
    plain sentence saying so, and the caller falls back to `repo_map` and `grep`. A tool
    that silently returns nothing is worse than a tool that is missing: the model reads
    an empty result as "no callers" and edits the function anyway.

    Tier is READ: the binary is asked questions, and the answers are printed. It is
    never given a write path, so there is nothing here for the gate to escalate.
    """
    mode = (a.get("mode") or "context").lower()
    query = (a.get("query") or "").strip()
    if mode not in ("context", "ask", "graph", "status", "sync"):
        return "ERROR: mode must be one of context, ask, graph, status, sync"
    exe = shutil.which("graphicle")
    if not exe:
        return ("graphicle is not installed, so there is no code graph for this repo.\n"
                "Install it (brew install graphicle-ai/tap/graphicle), run `graphicle setup`\n"
                "once in this directory, then call this tool again.\n"
                "Until then: repo_map gives the symbol outline, grep gives the call sites,\n"
                "and neither of them knows what depends on what.")
    cmd = [exe, mode]
    if query and mode in ("ask", "graph", "context"):
        cmd.append(query)
    if mode != "sync":
        cmd.append("--json")
    timeout = min(int(a.get("timeout") or 60), 180)
    try:
        proc = subprocess.run(cmd, cwd=str(ctx.root), capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return "ERROR: graphicle %s timed out after %ds" % (mode, timeout)
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0 and not out:
        return "ERROR: graphicle %s exited %d\n%s" % (mode, proc.returncode, err[:2000])
    if not out:
        return ("(graphicle returned nothing — the index is probably empty for this folder.\n"
                "Run mode=sync once, or check `graphicle doctor`. stderr: %s)" % (err[:500] or "none"))
    if len(out) > MAX_OUTPUT:
        out = out[:MAX_OUTPUT] + "\n[... truncated %d chars]" % (len(out) - MAX_OUTPUT)
    ctx.session.event("code_graph", mode=mode, query=query[:120], code=proc.returncode)
    return out


def _list_skills(ctx: ToolContext, a: dict) -> str:
    if not ctx.skills:
        return "no skills installed"
    return ctx.skills.index() or "no skills installed"


def _load_skill(ctx: ToolContext, a: dict) -> str:
    if not ctx.skills:
        return "ERROR: no skill library"
    name = a["name"]
    skill = ctx.skills.load(name)
    if not skill:
        return "ERROR: no such skill: %s. Available: %s" % (name, ", ".join(list(ctx.skills.skills)[:40]))
    files = ctx.skills.files(name)
    extra = ("\n\nFiles in this skill (read them with read_file): " + ", ".join(files)) if files else ""
    return "# Skill: %s\n\n%s%s" % (skill.name, skill.body, extra)


def _search_skills(ctx: ToolContext, a: dict) -> str:
    cat = ctx.catalogue
    if cat is None or not cat.rows:
        return "no catalogue installed (run `samhati skills sync`)"
    hits = cat.search(a["query"], k=int(a.get("k") or 10))
    if not hits:
        return "nothing in the catalogue matches %s (%d skills indexed)" % (a["query"], cat.count)
    rows = []
    for h in hits:
        rows.append("- %s  [%s]\n    %s" % (h.get("id"), h.get("category"),
                                          (h.get("description") or "")[:220]))
    return "%d of %d skills match:\n%s\n\nInstall or read one with load_skill(name)." % (
        len(hits), cat.count, "\n".join(rows))


def _todo(ctx: ToolContext, a: dict) -> str:
    action = (a.get("action") or "write").lower()
    if action == "read":
        if not ctx.todos:
            return "(no todos)"
        return "\n".join("%d. [%s] %s" % (i + 1, t.get("status", "pending"), t.get("text", ""))
                         for i, t in enumerate(ctx.todos))
    items = a.get("items") or []
    ctx.todos = [{"text": str(t), "status": "pending"} for t in items]
    ctx.session.event("todo", count=len(ctx.todos))
    return "plan set (%d steps):\n" % len(ctx.todos) + "\n".join(
        "%d. %s" % (i + 1, t["text"]) for i, t in enumerate(ctx.todos))


def _verify(ctx: ToolContext, a: dict) -> str:
    ok, cmd, out = run_verification(ctx.root, a.get("command"))
    ctx.session.verified = ok
    ctx.session.verify_output = out
    ctx.session.event("verify", command=cmd, ok=ok)
    return "%s  (%s)\n%s" % ("PASS" if ok else "FAIL", cmd or "no verifier found", out[:6000])


def run_verification(root: Path, command: Optional[str] = None) -> tuple:
    """Run the project's own tests. This is the only thing that may set verified."""
    root = Path(root)
    if command:
        cmd = command
    else:
        cmd = lang.command(root, "test") or ""
        if not cmd:
            for marker, candidate in VERIFY_CANDIDATES:
                if (root / marker).is_file():
                    cmd = " ".join(candidate)
                    break
    if not cmd:
        detected = ", ".join(lang.detect(root)) or "none"
        return False, "", ("no verifier found. Languages detected: %s. "
                           "Pass an explicit command, or add a test runner." % detected)
    code, out = diagnostics.run(cmd, root, timeout=900)
    # A runner that exits 0 because it found nothing is not evidence. This is the
    # difference between "the tests pass" and "no test was run".
    empty = diagnostics.NO_TESTS.search(out or "")
    if code == 0 and empty:
        return False, cmd, (out + "\n[no tests ran — an empty suite is not proof]")[:MAX_OUTPUT]
    return code == 0, cmd, out[:MAX_OUTPUT]


def _diagnose(ctx: ToolContext, a: dict) -> str:
    """Run the checks and return compressed diagnostics, not raw log."""
    kinds = a.get("kinds") or ["test", "lint", "build"]
    if isinstance(kinds, str):
        kinds = [kinds]
    result = diagnostics.check(ctx.root, kinds)
    diags = result["diagnostics"]
    ran = "; ".join("%s(%s) exit %s" % (c["command"], c["lang"], c["code"])
                    for c in result["checks"]) or "nothing to run"
    body = diagnostics.compress(diags, limit=int(a.get("limit") or 25),
                                context=int(a.get("context") or 1), root=ctx.root)
    skipped = [c for c in result["checks"] if c.get("skipped")]
    note = ""
    if skipped:
        # A skipped check is not a pass. Say so, and say how to install the tool.
        note = "\n\nnot checked (%d):" % len(skipped) + "".join(
            "\n  %s — %s%s" % (c["command"], c["reason"],
                               ("\n      fix: " + c["fix"]) if c.get("fix") else "")
            for c in skipped)
        ctx.session.event("diagnose_skipped", count=len(skipped))
    ctx.session.event("diagnose", checks=len(result["checks"]), diagnostics=len(diags))
    return "ran: %s\nok: %s\n\n%s%s" % (ran, result["ok"], body, note)


def _check_environment(ctx: ToolContext, a: dict) -> str:
    from . import config as config_mod, preflight
    checks = preflight.run(ctx.root, cfg=config_mod.load(), probe=bool(a.get("probe", False)))
    problems.PROBLEMS.items.clear()
    for c in checks:
        if c.status in (preflight.MISSING, preflight.BROKEN, preflight.DEGRADED):
            problems.add("missing-tool" if c.status == preflight.MISSING else "degraded",
                         c.label, c.detail,
                         c.fixes[0].command if c.fixes else "")
    text = preflight.render(checks, only_problems=True)
    if not text.strip().splitlines()[1:]:
        return "environment is complete: nothing missing"
    return text + "\n\nThe user must run an install command; you cannot install silently."


def _security_scan(ctx: ToolContext, a: dict) -> str:
    findings = audit_mod.scan(ctx.root, min_severity=a.get("min_severity") or "low")
    if a.get("entropy", True):
        findings += audit_mod.high_entropy_strings(ctx.root)
    ctx.session.event("audit", findings=len(findings))
    return audit_mod.report(findings, limit=int(a.get("limit") or 40))


def _perf_scan(ctx: ToolContext, a: dict) -> str:
    smells = perf_mod.scan(ctx.root, min_severity=a.get("min_severity") or "medium")
    ctx.session.event("perf", smells=len(smells))
    return perf_mod.report(smells, limit=int(a.get("limit") or 30))


def _impact(ctx: ToolContext, a: dict) -> str:
    files = a.get("files") or []
    if isinstance(files, str):
        files = [files]
    if not files:
        return "ERROR: files is required"
    return impact_mod.plan(ctx.root, files, depth=int(a.get("depth") or 5))


def _autofix(ctx: ToolContext, a: dict) -> str:
    """Formatters, safe text repairs and lint --fix. Every changed file is snapshotted."""
    dry = bool(a.get("dry_run"))
    if not dry:
        ctx.gate.check(WRITE, "run the project's formatters and safe repairs")
    result = diagnostics.autofix(ctx.root, snapshot=ctx.undo.snapshot, dry_run=dry)
    ctx.session.writes += len(result["touched"])
    rows = [("would run" if dry else "ran") + ":"]
    for act in result["actions"]:
        if act["step"] == "text":
            rows.append("  text  %s  %s" % (act["file"], ", ".join(act["rules"])))
        else:
            rows.append("  %-8s %s%s" % (act["step"], act["command"],
                                          "" if act.get("code", 0) == 0 else "  (exit %s)" % act.get("code")))
    if result["touched"]:
        rows.append("\ntouched %d file(s) — `samhati undo` reverses the text repairs" % len(result["touched"]))
    else:
        rows.append("\nnothing mechanical left to fix")
    return "\n".join(rows)


def _re_suspect(ctx: ToolContext, a: dict) -> str:
    """Reverse-engineer a file: identity, protections, sections, imports, evidence."""
    target = ctx.path(a["path"])
    if not target.is_file():
        return "ERROR: no such file: %s" % a["path"]
    ctx.gate.check(READ, "analyse binary %s" % ctx.rel(target))
    report = reverse_mod.suspect(target, read_strings=bool(a.get("strings", True)),
                                 run_tools=bool(a.get("tools", True)))
    if a.get("save"):
        paths = reverse_mod.save(report, ctx.root / ".samhati" / "re")
        ctx.session.event("re", path=ctx.rel(target), report=str(paths["markdown"]))
    else:
        ctx.session.event("re", path=ctx.rel(target))
    return reverse_mod.render_md(report)


def _clone_site(ctx: ToolContext, a: dict) -> str:
    url = a["url"]
    ctx.gate.check(EXEC, "fetch and capture %s" % url, {"command": "curl " + url})
    try:
        cap = webclone.capture(url, inline=bool(a.get("inline", True)),
                               allow_local=bool(a.get("allow_local")))
    except (RuntimeError, ValueError) as e:
        return "ERROR: %s" % e
    if cap.status >= 400:
        return "ERROR: HTTP %s from %s" % (cap.status, url)
    out = ctx.path(a.get("out") or ".")
    ctx.gate.check(WRITE, "write a capture of %s into %s" % (url, ctx.rel(out)))
    result = webclone.write_site(cap, out)
    ctx.session.writes += 3
    ctx.session.event("clone", url=url, assets=len(cap.assets))
    return ("captured %s (HTTP %s)\n"
            "  %s  (%d bytes, %d inlined assets)\n"
            "  %s  (design tokens)\n"
            "  %s  (manifest)\n"
            "title: %s" % (url, cap.status, ctx.rel(result["index"]),
                           len(cap.html), len(cap.assets), ctx.rel(result["design"]),
                           ctx.rel(result["manifest"]), cap.title or "(none)"))


def _fidelity(ctx: ToolContext, a: dict) -> str:
    url = a["url"]
    against = ctx.path(a["against"])
    index = against / "index.html" if against.is_dir() else against
    if not index.is_file():
        return "ERROR: no index.html at %s" % ctx.rel(index)
    ctx.gate.check(EXEC, "fetch %s for comparison" % url, {"command": "curl " + url})
    try:
        cap = webclone.capture(url, inline=False, allow_local=bool(a.get("allow_local")))
    except (RuntimeError, ValueError) as e:
        return "ERROR: %s" % e
    local_html = index.read_text(encoding="utf-8", errors="replace")
    css_path = index.parent / "styles.css"
    local_css = css_path.read_text(encoding="utf-8", errors="replace") if css_path.is_file() else ""
    result = webclone.fidelity(cap, local_html, local_css)
    ctx.session.event("fidelity", url=url, score=result["score"])
    return webclone.render_fidelity(result, url, ctx.rel(index))


# Tools whose output is one record per line. In code mode they return a list, because
# `for path in glob("*")` iterating the characters of a string is silent nonsense — and
# code mode exists to make a loop over results the obvious thing to write.
LINE_ORIENTED = {"glob", "grep", "list_dir", "search_code", "repo_map",
                 "list_skills", "search_skills", "re_suspect"}


def bind_tool(tool: "Tool", ctx: "ToolContext"):
    """A callable for code mode that accepts positional or keyword arguments.

    The interpreter calls `glob("*")`, a model might call `glob(pattern="*")`, and the
    tool itself wants one dict. Binding by the schema's property order is the only
    mapping that survives both.
    """
    names = list((tool.parameters.get("properties") or {}).keys())
    line_oriented = tool.name in LINE_ORIENTED

    def call(*args, **kwargs):
        payload: Dict[str, Any] = dict(zip(names, args))
        payload.update(kwargs)
        text = tool.fn(ctx, payload)
        if not line_oriented:
            return text
        text = str(text)
        if text.startswith(("ERROR", "DENIED")):
            return [text]              # one item, so the program still sees it
        return [line for line in text.splitlines() if line.strip()]
    call.__name__ = tool.name
    return call


def code_mode_tools(ctx: "ToolContext", names: Sequence[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    registry = getattr(ctx, "registry", None)
    if registry is None:
        return out
    for name in names:
        tool = registry.tools.get(name)
        if tool is not None:
            out[name] = bind_tool(tool, ctx)
    return out


def _code_mode(ctx: ToolContext, a: dict) -> str:
    """Run one program that calls the read-only tools, instead of N round trips."""
    source = a.get("program") or ""
    if not source.strip():
        return "ERROR: program is required"
    # Code mode gets the read-only surface. A write from inside a program would be
    # invisible to the gate's per-call approval, so it is not offered at all.
    allowed = ["read_file", "list_dir", "glob", "grep", "search_code", "repo_map",
               "load_skill", "list_skills", "search_skills", "re_suspect"]
    tools_map = code_mode_tools(ctx, allowed)
    if not tools_map:
        return "ERROR: code mode has no tools available"
    result = codemode.run(source, tools_map,
                          {"max_steps": int(a.get("max_steps") or codemode.MAX_STEPS),
                           "max_calls": int(a.get("max_calls") or codemode.MAX_CALLS)})
    ctx.session.event("code_mode", ok=result.get("ok"), calls=len(result.get("calls") or []))
    return codemode.render(result)


def _pixel_fidelity(ctx: ToolContext, a: dict) -> str:
    """Render both pages in a headless browser and count the pixels that differ."""
    original = a.get("original") or ""
    rebuilt = a.get("rebuilt") or ""
    if not original or not rebuilt:
        return "ERROR: original and rebuilt are both required"
    result = pixels_mod.compare_targets(
        original, rebuilt, width=int(a.get("width") or 1280),
        height=int(a.get("height") or 800), tolerance=int(a.get("tolerance") or 16))
    ctx.session.event("pixel_fidelity", ok=result.get("ok"),
                      match_pct=result.get("match_pct"))
    return pixels_mod.render(result)


def _lsp(ctx: ToolContext, a: dict) -> str:
    """Definitions, references and diagnostics from the project's language server."""
    action = (a.get("action") or "diagnostics").lower()
    if action not in ("definition", "references", "diagnostics"):
        return "ERROR: action must be definition, references or diagnostics"
    path = ctx.path(a["path"]) if a.get("path") else None
    if path is None:
        return "ERROR: path is required"
    result = lsp_mod.query(ctx.root, path, action, line=int(a.get("line") or 1),
                           col=int(a.get("col") or 1), wait=float(a.get("wait") or 10))
    ctx.session.event("lsp", action=action, path=ctx.rel(path), ok=result.get("ok"))
    if result.get("ok") and action == "references":
        locs = result.get("locations") or []
        ctx.session.event("lsp_references", count=len(locs))
    return lsp_mod.render(result)


def _web_fetch(ctx: ToolContext, a: dict) -> str:
    url = a["url"]
    if not url.startswith(("http://", "https://")):
        return "ERROR: url must be http(s)"
    ctx.gate.check(EXEC, "fetch %s" % url, {"command": "curl " + url})
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "samhati/0.1"})
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read(600_000).decode("utf-8", "replace")
    except Exception as e:
        return "ERROR: %s" % e
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:MAX_OUTPUT]


# ---------------------------------------------------------------------------
def default_tools(include_web: bool = True) -> List[Tool]:
    tools = [
        Tool("read_file", "Read a file with line numbers. Always read before you edit.",
             _obj({"path": S, "start_line": I, "end_line": I}, ["path"]), READ, _read_file),
        Tool("write_file", "Create or overwrite a file with exact content.",
             _obj({"path": S, "content": S}, ["path", "content"]), WRITE, _write_file),
        Tool("edit_file", "Replace an exact string in a file. old_string must match byte for byte.",
             _obj({"path": S, "old_string": S, "new_string": S, "replace_all": {"type": "boolean"}},
                  ["path", "old_string", "new_string"]), WRITE, _edit_file),
        Tool("list_dir", "List a directory.",
             _obj({"path": S}), READ, _list_dir),
        Tool("glob", "Find files by glob pattern, e.g. **/*.py.",
             _obj({"pattern": S, "path": S}, ["pattern"]), READ, _glob),
        Tool("grep", "Search file contents with a regular expression.",
             _obj({"pattern": S, "path": S, "max_results": I, "ignore_case": {"type": "boolean"}},
                  ["pattern"]), READ, _grep),
        Tool("run_shell", "Run a shell command in the project root. Output is truncated.",
             _obj({"command": S, "timeout": I}, ["command"]), EXEC, _run_shell),
        Tool("git", "Git helper: status, diff, log, show, add, commit, branch, stash, restore.",
             _obj({"action": S, "args": S}), WRITE, _git),
        Tool("search_code", "Ranked search over the repository by meaning-adjacent keywords.",
             _obj({"query": S, "k": I}, ["query"]), READ, _search_code),
        Tool("repo_map", "Outline of symbols per file, to orient yourself cheaply.",
             _obj({"limit": I}), READ, _repo_map),
        Tool("code_graph",
             "Ask an external code graph who calls a function, what depends on a symbol, "
             "or what was decided about a file. Read-only; says so plainly when the graph "
             "is not installed instead of returning an empty result.",
             _obj({"mode": {"type": "string", "enum": ["context", "ask", "graph", "status", "sync"]},
                   "query": S, "timeout": I}), READ, _code_graph),
        Tool("list_skills", "List installed agent skills.",
             _obj({}), READ, _list_skills),
        Tool("search_skills", "Search the full skill catalogue (1,600+ skills) by intent. "
             "Use this before load_skill when you are not sure what is installed.",
             _obj({"query": S, "k": I}, ["query"]), READ, _search_skills),
        Tool("load_skill", "Load a skill's full instructions by name.",
             _obj({"name": S}, ["name"]), READ, _load_skill),
        Tool("todo", "Write or read the plan for this task.",
             _obj({"action": S, "items": {"type": "array", "items": S}}), READ, _todo),
        Tool("verify", "Run the project's tests. This is the only proof a change works.",
             _obj({"command": S}), EXEC, _verify),
        Tool("diagnose", "Run the project's tests, linter and build, and return the errors "
             "as a short structured list instead of a wall of log. Use this instead of "
             "piping raw output through run_shell.",
             _obj({"kinds": {"type": "array", "items": S}, "limit": I, "context": I}), EXEC, _diagnose),
        Tool("pixel_fidelity", "Render two pages in a headless browser and count the "
             "pixels that differ. Use after clone_site to prove the rebuild looks like the "
             "original. Needs a browser and Pillow; says which is missing if not.",
             _obj({"original": S, "rebuilt": S, "width": I, "height": I, "tolerance": I},
                  ["original", "rebuilt"]), EXEC, _pixel_fidelity),
        Tool("code_mode", "Run one small program that calls the read-only tools, instead of "
             "one tool call per item. Python subset: loops, ifs, comprehensions, f-strings. "
             "No imports, no files, no network. Write-only tools are not available here.",
             _obj({"program": S, "max_steps": I, "max_calls": I}, ["program"]), EXEC, _code_mode),
        Tool("lsp", "Ask the project's language server: where is this defined, what "
             "references it, or what does it diagnose. Real analysis, not a regex — and it "
             "says so plainly when no server is installed.",
             _obj({"action": S, "path": S, "line": I, "col": I, "wait": I}, ["action", "path"]),
             READ, _lsp),
        Tool("check_environment", "Report what is missing from this machine — test runners, "
             "linters, reverse-engineering tools, provider routes — with the exact install "
             "command for each. Use when something fails for environmental reasons.",
             _obj({"probe": {"type": "boolean"}}), READ, _check_environment),
        Tool("security_scan", "Deterministic security scan: secrets, dangerous APIs, injection, "
             "unsafe config. No model involved.",
             _obj({"min_severity": S, "limit": I, "entropy": {"type": "boolean"}}), READ, _security_scan),
        Tool("perf_scan", "Static performance smells: N+1 queries, quadratic loops, string "
             "concatenation in loops, repeated DOM queries.",
             _obj({"limit": I, "min_severity": S}), READ, _perf_scan),
        Tool("impact", "Before editing: which tests and which files transitively depend on these files.",
             _obj({"files": {"type": "array", "items": S}, "depth": I}, ["files"]), READ, _impact),
        Tool("re_suspect", "Reverse-engineer a file: format, architecture, protections, sections, "
             "imports, fingerprints and strings — each claim with its source. Parses ELF, PE and "
             "Mach-O in pure Python; uses readelf/objdump/rabin2 when installed.",
             _obj({"path": S, "strings": {"type": "boolean"}, "tools": {"type": "boolean"},
                   "save": {"type": "boolean"}}, ["path"]), READ, _re_suspect),
        Tool("clone_site", "Capture a web page into a self-contained local copy and extract its "
             "design tokens into DESIGN.md. Use before rebuilding a UI.",
             _obj({"url": S, "out": S, "inline": {"type": "boolean"},
                   "allow_local": {"type": "boolean"}}, ["url"]), WRITE, _clone_site),
        Tool("fidelity", "Score a local rebuild against the live original: title, headings, text, "
             "palette, type, counts, structure. Deterministic, no browser.",
             _obj({"url": S, "against": S, "allow_local": {"type": "boolean"}}, ["url", "against"]),
             EXEC, _fidelity),
        Tool("autofix", "Run the project's formatters, safe text repairs (trailing whitespace, "
             "final newline, line endings) and lint --fix. Every changed file is undoable.",
             _obj({"dry_run": {"type": "boolean"}}), WRITE, _autofix),
    ]
    if include_web:
        tools.append(Tool("web_fetch", "Fetch a URL and return it as plain text.",
                          _obj({"url": S}, ["url"]), EXEC, _web_fetch))
    return tools


class Registry:
    def __init__(self, tools: Optional[List[Tool]] = None):
        self.tools = {t.name: t for t in (tools or default_tools())}

    def add(self, tool: "Tool") -> None:
        """Register one more tool. Used by plugins; refuses to shadow a built-in."""
        if tool.name in self.tools:
            raise ValueError("a tool named %r already exists" % tool.name)
        self.tools[tool.name] = tool

    def schemas(self) -> List[dict]:
        return [t.schema() for t in self.tools.values()]

    def names(self) -> List[str]:
        return list(self.tools)

    def execute(self, name: str, args: dict, ctx: ToolContext) -> str:
        tool = self.tools.get(name)
        if not tool:
            close = [n for n in self.tools if name.lower() in n or n in name.lower()]
            return "ERROR: unknown tool %s%s" % (name, (". Did you mean %s?" % ", ".join(close)) if close else "")
        ctx.session.tool_calls += 1
        try:
            return tool.fn(ctx, args or {})
        except Denied as e:
            ctx.session.denied += 1
            ctx.session.event("denied", tool=name, reason=str(e))
            return "DENIED: %s" % e
        except ToolError as e:
            return "ERROR: %s" % e
        except Exception as e:  # a tool must never take the loop down
            ctx.session.event("tool_error", tool=name, error=str(e))
            return "ERROR: %s: %s" % (type(e).__name__, e)
