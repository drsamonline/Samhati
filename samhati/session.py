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

from . import cost as cost_mod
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
        # tokens are factual; cost is derived and labelled as such
        self.usage: Dict[str, int] = {"prompt": 0, "completion": 0, "total": 0, "known": False}
        self.cost_usd: Optional[float] = None
        self.cost_known = False
        self.cost_reason = ""
        self.turns: List[Dict[str, Any]] = []
        self.path: Optional[Path] = None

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

    def add_usage(self, raw: Optional[Dict[str, Any]]) -> None:
        """Fold one provider response's usage into the session totals."""
        used = cost_mod.normalise_usage(raw)
        if not used["known"]:
            return
        self.usage["prompt"] += used["prompt"]
        self.usage["completion"] += used["completion"]
        self.usage["total"] += used["total"]
        self.usage["known"] = True
        self._recompute_cost()

    def _recompute_cost(self) -> None:
        from . import config as config_mod
        cfg = config_mod.load()
        overrides = ((cfg.get("cost") or {}).get("prices")) or {}
        est = cost_mod.estimate(self.usage, self.model, self.provider, overrides)
        self.cost_known = bool(est["known"])
        self.cost_usd = est["usd"]
        self.cost_reason = est.get("reason", "")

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
            "tokens": dict(self.usage),
            "cost_usd": self.cost_usd,
            "cost_known": self.cost_known,
        }

    # -- durability ------------------------------------------------------
    def to_dict(self, messages: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        data = self.summary()
        data.update({"created": self.started, "updated": time.time(),
                     "cwd": str(Path.cwd()), "turns": self.turns[-50:],
                     "cost_reason": self.cost_reason})
        if messages:
            data["messages"] = messages[-40:]
        return mask_record(data)

    def save_state(self, messages: Optional[List[Dict[str, Any]]] = None) -> Optional[Path]:
        """One file per session, under .samhati/sessions/, so a run can be resumed."""
        try:
            folder = self.root / "sessions"
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / ("%s.json" % self.id)
            target.write_text(json.dumps(self.to_dict(messages), indent=2), encoding="utf-8")
            self.path = target
            return target
        except OSError:
            return None

    @classmethod
    def load_state(cls, path: Path) -> Optional[Dict[str, Any]]:
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    @classmethod
    def list_states(cls, root: Optional[Path] = None, limit: int = 20) -> List[Dict[str, Any]]:
        base = Path(root or Path.cwd())
        # Accept either the project root or the .samhati directory itself: passing one
        # where the other is expected used to return an empty list, which reads as
        # "no sessions" rather than "wrong path".
        folder = base / "sessions" if (base / "sessions").is_dir() else base / ".samhati" / "sessions"
        if not folder.is_dir():
            return []
        out = []
        for path in sorted(folder.glob("*.json"), reverse=True)[:limit]:
            data = cls.load_state(path)
            if data:
                data["_path"] = str(path)
                out.append(data)
        return out

    @classmethod
    def latest_state(cls, root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
        states = cls.list_states(root, limit=1)
        return states[0] if states else None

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
