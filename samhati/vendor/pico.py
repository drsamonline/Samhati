"""Code taken directly from Dr Sohil Momin's own repositories.

Samhati is PolyForm Noncommercial 1.0.0, and so are pico, KILN, lm-kit,
search-kit, weft8-kit and registry, so this code can be lifted rather than
re-imagined. Each function below names the file it came from and what was changed.

  pico/pico/base.py     mask_cmd(), utf8_console()
  pico/pico/ledger.py   the bounded, rotating audit ledger (LEDGER_CAP / KEEP / DAYS)

Changes from the originals are marked CHANGED, so a diff against the source is
easy to read.
"""
from __future__ import annotations

import datetime
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

# ---------------------------------------------------------------------------
# From pico/pico/base.py, verbatim regex plus a wider net.
# ---------------------------------------------------------------------------
# ORIGINAL: matched only `remember|contact|site <key>:` and `telegram|llm token|key`.
# CHANGED: a coding agent leaks secrets through HTTP headers, flags and URLs far
# more often than through a `remember` command, so those are covered too.
MASK_CMD = re.compile(
    r"((?:--?(?:password|passwd|token|api[-_]?key|secret|auth|bearer)\s*[=:]?\s*)(\S+)"
    r"|((?:Authorization|X-Api-Key|PRIVATE-TOKEN)\s*:\s*(?:Bearer\s+)?)(\S+)"
    r"|(^((?:remember|contact|site)\s+\w+\s*[:=]\s*))(\S+)"
    r"|(^((?:telegram|llm)\s+(?:token|key)\s+))(\S+))",
    re.I,
)

# CHANGED: provider key shapes, which no flag-based rule can catch.
MASK_TOKEN = re.compile(
    r"\b(sk-[A-Za-z0-9_\-]{12,}"
    r"|sk-ant-[A-Za-z0-9_\-]{12,}"
    r"|ghp_[A-Za-z0-9]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|AIza[0-9A-Za-z_\-]{30,}"
    r"|xox[baprs]-[A-Za-z0-9\-]{10,}"
    r"|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})\b"
)


def mask_cmd(cmd: str) -> str:
    """Redact credentials from a command before it is logged or shown.

    ORIGINAL: `mask_cmd(cmd)` returned `head + "<redacted>"`.
    CHANGED: applies to every match rather than only the leading one, and then
    scrubs bare provider keys anywhere in the string.
    """
    if not cmd:
        return cmd
    out = cmd
    for m in list(MASK_CMD.finditer(out)):
        if m.group(2):
            out = out.replace(m.group(0), m.group(1)[: -len(m.group(2))] + "<redacted>", 1)
        elif m.group(4):
            out = out.replace(m.group(0), m.group(3) + "<redacted>", 1)
        elif m.group(6):
            out = out.replace(m.group(0), m.group(5) + "<redacted>", 1)
        elif m.group(8):
            out = out.replace(m.group(0), m.group(7) + "<redacted>", 1)
    return MASK_TOKEN.sub("<redacted>", out)


def utf8_console(streams=None) -> None:
    """From pico/pico/base.py, verbatim in behaviour.

    A Windows console defaults to cp1252, and a single Devanagari category name
    raises UnicodeEncodeError before anything reaches the user. UTF-8 where the
    stream allows it, replacement characters where it does not.
    """
    for stream in (streams if streams is not None else (sys.stdout, sys.stderr)):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            try:
                stream.errors = "replace"
            except Exception:
                pass


# ---------------------------------------------------------------------------
# From pico/pico/ledger.py — the bounded ledger.
# ---------------------------------------------------------------------------
class RotatingLedger:
    """Append one JSON line at a time, rotating at a cap so the file cannot grow forever.

    From pico's `LedgerMixin._append_ledger`. Samhati's v0.1 runs.jsonl grew without
    limit; this is the fix, taken from code that already solved it.

    `ledger-<stamp>.jsonl` is the previous generation. Older generations are dropped
    once there are more than `keep` of them *and* they are older than `days`, so a
    quiet week is never erased.
    """

    CAP = 5000
    KEEP = 5
    DAYS = 30

    def __init__(self, path: Path, cap: Optional[int] = None,
                 keep: Optional[int] = None, days: Optional[int] = None):
        self.path = Path(path)
        self.cap = cap or self.CAP
        self.keep = keep or self.KEEP
        self.days = days or self.DAYS
        self.lines = self._count()

    def _count(self) -> int:
        try:
            with self.path.open("rb") as fh:
                return sum(1 for _ in fh)
        except OSError:
            return 0

    def append(self, record: dict) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except (OSError, TypeError):
            return False
        self.lines += 1
        if self.lines >= self.cap:
            self._rotate()
        return True

    def _rotate(self) -> None:
        self.lines = 0
        try:
            # microseconds: two rotations in the same second must not collide, and
            # the names still sort chronologically.
            stamp = datetime.datetime.now().strftime("%Y%m%dT%H%M%S%f")
            self.path.rename(self.path.with_name("%s-%s.jsonl" % (self.path.stem, stamp)))
            gens = sorted(self.path.parent.glob("%s-*.jsonl" % self.path.stem))
            cut = (datetime.datetime.now() - datetime.timedelta(days=self.days)).timestamp()
            for extra in gens[: -self.keep]:
                try:
                    if extra.stat().st_mtime < cut:
                        extra.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def read_all(self) -> list:
        out = []
        for f in sorted(self.path.parent.glob("%s*.jsonl" % self.path.stem)):
            try:
                for line in f.read_text(encoding="utf-8").splitlines():
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
            except OSError:
                continue
        return out


def mask_record(record: dict) -> dict:
    """Mask secrets in every string value of an event record, one level deep plus lists."""
    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return mask_cmd(value)
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        return value

    return {k: clean(v) for k, v in record.items()}
