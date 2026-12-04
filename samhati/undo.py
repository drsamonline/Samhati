"""Every mutation is reversible.

Before a tool writes anything, the prior bytes (or their absence) are recorded in
a session snapshot directory. `undo` replays them in reverse. The pattern is
pico's: handlers register an inverse, and undo is a replay, not a best guess.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


class UndoLog:
    def __init__(self, root: Optional[Path] = None, session: Optional[str] = None):
        self.session = session or time.strftime("%Y%m%d-%H%M%S")
        self.root = Path(root or Path.cwd() / ".samhati" / "undo") / self.session
        self.entries: List[Dict[str, Any]] = []
        self._seq = 0

    @property
    def path(self) -> Path:
        return self.root

    def snapshot(self, target: Path) -> Dict[str, Any]:
        """Record the current state of `target` before it changes."""
        target = Path(target)
        self._seq += 1
        entry: Dict[str, Any] = {
            "seq": self._seq,
            "path": str(target),
            "existed": target.exists(),
            "backup": None,
        }
        if target.exists() and target.is_file():
            self.root.mkdir(parents=True, exist_ok=True)
            backup = self.root / ("%04d_%s" % (self._seq, target.name))
            try:
                shutil.copy2(target, backup)
                entry["backup"] = str(backup)
            except OSError:
                entry["backup"] = None
        self.entries.append(entry)
        self._flush()
        return entry

    def _flush(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            (self.root / "log.json").write_text(
                json.dumps(self.entries, indent=2), encoding="utf-8")
        except OSError:
            pass

    def undo(self, count: int = 1) -> List[str]:
        """Reverse the last `count` mutations. Returns a human-readable log."""
        done: List[str] = []
        for entry in reversed(self.entries[-count:] if count > 0 else list(reversed(self.entries))):
            target = Path(entry["path"])
            try:
                if entry["existed"] and entry.get("backup"):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(entry["backup"], target)
                    done.append("restored " + str(target))
                elif not entry["existed"] and target.exists():
                    target.unlink()
                    done.append("removed " + str(target))
                else:
                    done.append("skipped " + str(target) + " (no backup)")
            except OSError as e:
                done.append("failed " + str(target) + ": " + str(e))
            self.entries.remove(entry)
        self._flush()
        return done

    @classmethod
    def latest(cls, root: Optional[Path] = None) -> Optional["UndoLog"]:
        base = Path(root or Path.cwd() / ".samhati" / "undo")
        if not base.is_dir():
            return None
        dirs = sorted([d for d in base.iterdir() if d.is_dir()])
        if not dirs:
            return None
        log = cls(base.parent, dirs[-1].name)
        log.root = dirs[-1]
        try:
            log.entries = json.loads((dirs[-1] / "log.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.entries = []
        return log
