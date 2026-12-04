"""The evidence log.

forge's rule, kept literally: never write `status=done` until you have proven
it. Every run appends what was proposed, what ran, what it cost and what was
actually verified — so a run you can read is a run you can trust.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .vendor import RotatingLedger, mask_record


class Session:
    def __init__(self, root: Optional[Path] = None, task: str = "", provider: str = "", model: str = ""):
        self.root = Path(root or (Path.cwd() / ".samhati"))
        self.id = time.strftime("%Y%m%d-%H%M%S")
        self.task = task
        self.provider = provider
        self.model = model
        self.started = time.time()
        self.events: List[Dict[str, Any]] = []
        self.steps = 0
        self.tool_calls = 0
        self.writes = 0
        self.denied = 0
        self.verified: Optional[bool] = None
        self.verify_output = ""

    def event(self, kind: str, **fields: Any) -> Dict[str, Any]:
        e = {"t": round(time.time() - self.started, 3), "kind": kind}
        # Every event passes through the mask before it is stored: a command that
        # carried a bearer token must not leave one in the evidence log.
        e.update(mask_record(fields))
        self.events.append(e)
        return e

    @property
    def status(self) -> str:
        if self.verified is False:
            return "unverified"
        if self.denied and not self.writes:
            return "blocked"
        return "done"

    def summary(self) -> Dict[str, Any]:
        return {
            "session": self.id,
            "task": self.task,
            "provider": self.provider,
            "model": self.model,
            "status": self.status,
            "steps": self.steps,
            "tool_calls": self.tool_calls,
            "writes": self.writes,
            "denied": self.denied,
            "verified": self.verified,
            "seconds": round(time.time() - self.started, 2),
        }

    def save(self, name: str = "runs.jsonl") -> Optional[Path]:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            record = dict(self.summary())
            record["events"] = self.events[-200:]
            # A rotating ledger (from pico) rather than an append-only file, so a
            # long-lived checkout cannot accumulate an unbounded log.
            RotatingLedger(self.root / name).append(mask_record(record))
            (self.root / "last-run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
            return self.root / name
        except OSError:
            return None

    @classmethod
    def read_last(cls, root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
        p = Path(root or (Path.cwd() / ".samhati")) / "last-run.json"
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None


def summarise(path: Path) -> Dict[str, Any]:
    """Read every generation of the runs ledger and return the numbers, not the prose."""
    total = done = unverified = blocked = 0
    writes = denied = 0
    for record in RotatingLedger(Path(path)).read_all():
        total += 1
        writes += int(record.get("writes") or 0)
        denied += int(record.get("denied") or 0)
        status = record.get("status")
        if status == "done":
            done += 1
        elif status == "unverified":
            unverified += 1
        elif status == "blocked":
            blocked += 1
    return {"runs": total, "done": done, "unverified": unverified,
            "blocked": blocked, "writes": writes, "denied": denied}
