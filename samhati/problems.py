"""A place for the things that went wrong but did not stop the run.

The rule this enforces: a tool that skips work must say it skipped work. Silently
ignoring an unreadable file, a malformed config or a missing binary is how a report
ends up confidently wrong.

Commands collect problems here and print them at the end. Nothing is fatal, nothing
is hidden.
"""
from __future__ import annotations

import json
import traceback
from typing import Any, Dict, List, Optional

KINDS = ("config", "missing-tool", "unreadable", "skipped", "degraded", "provider", "other")


class Problems:
    """A per-run collector. Cheap, ordered, and printable."""

    def __init__(self, limit: int = 200):
        self.items: List[Dict[str, str]] = []
        self.limit = limit

    def add(self, kind: str, what: str, detail: str = "", fix: str = "") -> None:
        if len(self.items) >= self.limit:
            return
        # Masked on the way in, not on the way out: a renderer added later cannot
        # leak what was never stored. Same rule as the evidence log.
        from .vendor import mask_cmd
        self.items.append({"kind": kind if kind in KINDS else "other",
                           "what": mask_cmd(str(what))[:200],
                           "detail": mask_cmd(str(detail))[:400],
                           "fix": mask_cmd(str(fix))[:300]})

    def missing_tool(self, name: str, why: str = "", fix: str = "") -> None:
        self.add("missing-tool", name, why, fix)

    def unreadable(self, path: Any, error: Any) -> None:
        self.add("unreadable", str(path), str(error)[:200])

    def extend(self, other: "Problems") -> None:
        for item in other.items:
            self.add(item["kind"], item["what"], item["detail"], item["fix"])

    def __len__(self) -> int:
        return len(self.items)

    def by_kind(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for item in self.items:
            out[item["kind"]] = out.get(item["kind"], 0) + 1
        return out

    def summary(self) -> str:
        if not self.items:
            return ""
        counts = ", ".join("%s=%d" % (k, v) for k, v in sorted(self.by_kind().items()))
        return "%d problem(s): %s" % (len(self.items), counts)

    def render(self, limit: int = 12) -> str:
        if not self.items:
            return ""
        rows = [self.summary(), ""]
        for item in self.items[:limit]:
            rows.append("  [%s] %s" % (item["kind"], item["what"]))
            if item["detail"]:
                rows.append("      %s" % item["detail"])
            if item["fix"]:
                rows.append("      fix: %s" % item["fix"])
        if len(self.items) > limit:
            rows.append("  ... and %d more" % (len(self.items) - limit))
        return "\n".join(rows)

    def as_dict(self) -> Dict[str, Any]:
        return {"count": len(self.items), "by_kind": self.by_kind(), "items": self.items}


# The process-wide collector. A module-level singleton is the honest choice here:
# every layer already shares a process, and threading a context object through
# every helper would cost more than it buys.
PROBLEMS = Problems()


def add(kind: str, what: str, detail: str = "", fix: str = "") -> None:
    PROBLEMS.add(kind, what, detail, fix)


def render(limit: int = 12) -> str:
    return PROBLEMS.render(limit)


def reset() -> None:
    PROBLEMS.items.clear()


def error_block(exc: BaseException, debug: bool = False, where: str = "") -> str:
    """The block printed when something breaks: what, where, environment, what to do."""
    import platform
    import sys
    from . import __version__

    rows = ["Something broke.", "",
            "  what : %s: %s" % (type(exc).__name__, str(exc)[:300] or "(no message)")]
    if where:
        rows.append("  where: %s" % where)
    rows.append("  env  : samhati %s, python %s, %s" % (
        __version__, sys.version.split()[0], platform.platform()))
    rows.append("")
    rows.append("  next : run the same command with --debug for a traceback.")
    rows.append("         If it is a bug, open an issue with this block:")
    rows.append("         https://github.com/drsamonline/Samhati/issues/new")
    if debug:
        rows.append("")
        rows.append(traceback.format_exc())
    return "\n".join(rows)


def to_json() -> str:
    return json.dumps(PROBLEMS.as_dict(), indent=2)


def persist(root: Any = None, name: str = "problems.json") -> Optional[Any]:
    """Write the registry to .samhati/ so a crash does not take it with it."""
    from pathlib import Path
    if not PROBLEMS.items:
        return None
    target = Path(root or Path.cwd()) / ".samhati" / name
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(PROBLEMS.as_dict(), indent=2), encoding="utf-8")
        return target
    except OSError:
        return None
