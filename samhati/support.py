"""A support bundle: one file that answers "what is your setup?" before anyone asks.

When something breaks, the expensive part is not the fix — it is the six messages spent
establishing the Python version, the provider, the config, whether the tool was installed
and what the last run did. This collects all of it, redacted, into one paste-able document.

The redaction rule is absolute: a key is never printed, only whether it is set. Config
values that look like credentials become `<set>` or `<unset>`, and every string passes
through the same masker the evidence log uses.
"""
from __future__ import annotations

import json
import os
import platform
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__, problems
from .vendor import mask_cmd

ISSUE_URL = "https://github.com/drsamonline/Samhati/issues/new"

# Names whose *value* must never appear, only their presence.
SECRET_HINT = re.compile(r"(?i)(key|token|secret|password|passwd|credential|auth|bearer)")

# Environment variables worth reporting by name only.
REPORTED_ENV = [
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
    "GROQ_API_KEY", "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "TOGETHER_API_KEY",
    "MISTRAL_API_KEY", "XAI_API_KEY", "CEREBRAS_API_KEY", "SUI_API_KEY",
    "OLLAMA_HOST", "SAMHATI_HOME", "SAMHATI_PROVIDER", "SAMHATI_MODEL",
    "SAMHATI_SKILLS", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
]


def redact(value: Any, name: str = "") -> Any:
    """Replace a credential with its presence, never its value."""
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, name) for v in value]
    if isinstance(value, str):
        if name and SECRET_HINT.search(name) and value:
            return "<set:%d chars>" % len(value)
        return mask_cmd(value)
    return value


PROXY_VARS = {"HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY"}


def describe_env(name: str, value: Optional[str]) -> str:
    """What to print for one variable. Never the credential, never a proxy password."""
    if value is None:
        return "unset"
    if SECRET_HINT.search(name):
        return "set (%d chars)" % len(value)
    if name in PROXY_VARS:
        # A proxy URL often carries a user:password. Report the shape, not the secret,
        # and do not publish internal hostnames into a public issue.
        if name == "NO_PROXY":
            return "set (%d entries, not shown)" % len([p for p in value.split(",") if p.strip()])
        if "@" in value:
            scheme = value.split("://")[0] if "://" in value else "proxy"
            return "%s://<redacted-credentials>@<host not shown>" % scheme
        return "set (host not shown)"
    return "`%s`" % mask_cmd(value)[:80]


def env_block() -> List[str]:
    rows = ["| variable | state |", "|---|---|"]
    for name in REPORTED_ENV:
        rows.append("| `%s` | %s |" % (name, describe_env(name, os.environ.get(name))))
    return rows


def runtime_block() -> List[str]:
    return [
        "| | |", "|---|---|",
        "| samhati | %s |" % __version__,
        "| python | %s |" % sys.version.split()[0],
        "| executable | `%s` |" % sys.executable,
        "| platform | %s |" % platform.platform(),
        "| machine | %s |" % platform.machine(),
        "| cwd | `%s` |" % Path.cwd(),
        "| local time | %s |" % time.strftime("%Y-%m-%d %H:%M:%S %Z"),
    ]


def doctor_block(root: Path) -> List[str]:
    """Every check, with its status. No values that could be credentials."""
    try:
        from . import config as config_mod, preflight
        checks = preflight.run(root, cfg=config_mod.load(), probe=False)
    except Exception as e:                                  # noqa: BLE001
        return ["(preflight failed: %s)" % type(e).__name__]
    counts = preflight.summary(checks)
    rows = ["%d checks — %d ok, %d missing, %d broken, %d degraded, %d optional" % (
        len(checks), counts["ok"], counts["missing"], counts["broken"],
        counts["degraded"], counts["optional"]), "",
        "| status | check | detail |", "|---|---|---|"]
    for c in checks:
        detail = mask_cmd(c.detail)[:110].replace("|", "\\|")
        rows.append("| %s | %s | %s |" % (c.status, c.label, detail))
    return rows


def config_block(root: Path) -> List[str]:
    """The config of the project being described, then the user config — not Path.cwd()."""
    from . import config as config_mod
    candidates = [Path(root) / config_mod.CONFIG_NAME,
                  config_mod.HOME / config_mod.CONFIG_NAME]
    files: List[Path] = []
    seen: set = set()
    for path in candidates:
        key = str(path)
        if key in seen or not path.is_file():
            continue
        seen.add(key)
        files.append(path)
    if not files:
        return ["No config file; defaults in use."]
    rows = []
    for path in files:
        rows.append("### `%s`" % path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            rows += ["", "Could not read it: `%s`" % mask_cmd(str(e))[:200], ""]
            continue
        safe = redact(data)
        rows += ["", "```json", json.dumps(safe, indent=2)[:3000], "```", ""]
    return rows


def git_block(root: Path) -> List[str]:
    import subprocess

    def run(*args: str) -> str:
        try:
            out = subprocess.run(["git", *args], cwd=str(root), capture_output=True,
                                 text=True, timeout=10)
            return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    if not (Path(root) / ".git").exists():
        return ["Not a git repository."]
    dirty = [l for l in run("status", "--porcelain").splitlines() if l.strip()]
    return [
        "| | |", "|---|---|",
        "| branch | `%s` |" % (run("branch", "--show-current") or "(detached)"),
        "| commit | `%s` |" % (run("log", "-1", "--pretty=%h %s")[:100] or "(none)"),
        "| dirty files | %d |" % len(dirty),
        "| remote | `%s` |" % (run("remote", "get-url", "origin") or "(none)"),
    ]


def run_block(root: Path) -> List[str]:
    from . import session as session_mod
    last = session_mod.Session.read_last(Path(root) / ".samhati")
    rows: List[str] = []
    if last:
        rows += ["| | |", "|---|---|"]
        for key in ("session", "task", "provider", "model", "status", "steps",
                    "tool_calls", "writes", "denied", "verified", "seconds",
                    "tokens", "cost_usd", "cost_known"):
            if key in last:
                value = mask_cmd(str(last.get(key)))[:100]
                rows.append("| %s | %s |" % (key, value))
        rows.append("")
    ledger = Path(root) / ".samhati" / "runs.jsonl"
    if ledger.is_file():
        counts = session_mod.summarise(ledger)
        rows.append("- runs: {runs}, done: {done}, unverified: {unverified}, "
                    "blocked: {blocked}, writes: {writes}, denied: {denied}".format(**counts))
        rows.append("")
    else:
        rows.append("No runs recorded in this project.")
    return rows


def recent_problems_block(root: Path) -> List[str]:
    path = Path(root) / ".samhati" / "problems.json"
    if not path.is_file():
        return ["No persisted problems."]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ["The problems file could not be read."]
    rows = ["%d problem(s) from the last run that wrote one." % data.get("count", 0), ""]
    for item in data.get("items", [])[:25]:
        rows.append("- [%s] %s — %s" % (item.get("kind"), mask_cmd(item.get("what", ""))[:90],
                                        mask_cmd(item.get("detail", ""))[:120]))
    return rows


def build(root: Optional[Path] = None, include_transcript: bool = False) -> str:
    """The whole document. Safe to paste into a public issue."""
    root = Path(root or Path.cwd())
    parts = [
        "# Samhati support bundle",
        "",
        # One literal, one placeholder: three adjacent literals with a trailing % each
        # become three list items, and the last one gets the whole tuple.
        ("Generated {stamp}. Credentials are never included: a key appears as `set` or "
         "`unset`, never as a value. Read it before you paste it, and remove anything you "
         "would not put in public.").format(stamp=time.strftime("%Y-%m-%d %H:%M:%S")),
        "",
        "## Runtime", "",
    ]
    parts += runtime_block()
    parts += ["", "## Environment", ""] + env_block()
    parts += ["", "## Checks", ""] + doctor_block(root)
    parts += ["", "## Configuration", ""] + config_block(root)
    parts += ["", "## Repository", ""] + git_block(root)
    parts += ["", "## Last run", ""] + run_block(root)
    parts += ["", "## Problems recorded", ""] + recent_problems_block(root)

    if problems.PROBLEMS.items:
        parts += ["", "## Problems from this invocation", "",
                  "```", problems.render(), "```"]

    if include_transcript:
        path = root / ".samhati" / "last-run.json"
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                events = data.get("events") or []
                parts += ["", "## Transcript (events)", "", "```json",
                          json.dumps(events[-60:], indent=1)[:8000], "```"]
            except (OSError, ValueError):
                parts += ["", "The last-run file could not be read."]

    parts += [
        "",
        "## What to do with this", "",
        "1. Open an issue: %s" % ISSUE_URL,
        "2. Paste this file, or attach it if you generated the zip.",
        "3. Say what you ran and what you expected instead.",
        "",
        "Nothing above contains a credential. If you added something yourself, check it first.",
    ]
    return "\n".join(parts)


def write(root: Optional[Path] = None, out: Optional[Path] = None,
          as_zip: bool = False, include_transcript: bool = False) -> Dict[str, Path]:
    """Write the bundle, optionally with the machine-readable files beside it."""
    root = Path(root or Path.cwd())
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = Path(out) if out else root / ("samhati-support-%s.md" % stamp)
    text = build(root, include_transcript=include_transcript)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    written: Dict[str, Path] = {"bundle": target}

    if not as_zip:
        return written

    archive = target.with_suffix(".zip")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("support-bundle.md", text)
        for name, rel in (("last-run.json", ".samhati/last-run.json"),
                          ("problems.json", ".samhati/problems.json")):
            path = root / rel
            if path.is_file():
                try:
                    zf.writestr(name, mask_cmd(path.read_text(encoding="utf-8")))
                except OSError:
                    pass
        zf.writestr("doctor.json", _doctor_json(root))
    written["zip"] = archive
    return written


def _doctor_json(root: Path) -> str:
    try:
        from . import config as config_mod, preflight
        checks = preflight.run(root, cfg=config_mod.load(), probe=False)
        return json.dumps([c.as_dict() for c in checks], indent=2, default=str)
    except Exception as e:                                  # noqa: BLE001
        return json.dumps({"error": type(e).__name__})
