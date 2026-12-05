"""Give a hex colour a name.

`samhati clone` extracts a palette and used to report `#0072f5` — accurate and unhelpful.
The named table comes from tokens-kit (the Lobe UI token set), vendored as data, so a
palette reads `#0072f5 (Geekblue)` and a rebuild can say "you used Blue where the original
used Geekblue".

Exact match first, then nearest by RGB distance, and never a name further than a stated
threshold — a wrong name is worse than no name.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Optional, Tuple

DATA = Path(__file__).resolve().parent / "data" / "colours.json"
MAX_DISTANCE = 24.0          # about 9% of the RGB diagonal; beyond this, no name is honest

_table: Optional[Dict[str, str]] = None


def table() -> Dict[str, str]:
    global _table
    if _table is None:
        try:
            _table = json.loads(DATA.read_text(encoding="utf-8")).get("colours") or {}
        except (OSError, ValueError):
            _table = {}
    return _table


def _rgb(value: str) -> Optional[Tuple[int, int, int]]:
    text = (value or "").strip().lower()
    if not text.startswith("#"):
        return None
    body = text[1:]
    if len(body) == 3:
        body = "".join(c * 2 for c in body)
    if len(body) != 6:
        return None
    try:
        return int(body[0:2], 16), int(body[2:4], 16), int(body[4:6], 16)
    except ValueError:
        return None


def name_for(value: str) -> str:
    """The token name for this colour, or an empty string when none is close enough."""
    text = (value or "").strip().lower()
    known = table()
    if text in known:
        return known[text]
    rgb = _rgb(text)
    if rgb is None or not known:
        return ""
    best_name = ""
    best = MAX_DISTANCE
    for hex_value, name in known.items():
        other = _rgb(hex_value)
        if other is None:
            continue
        distance = sum((a - b) ** 2 for a, b in zip(rgb, other)) ** 0.5
        if distance < best:
            best = distance
            best_name = name
    return best_name


def describe(value: str) -> str:
    """`#0072f5 (Geekblue)`, or the bare hex when no name fits."""
    name = name_for(value)
    return "%s (%s)" % (value, name) if name else value


def annotate(values) -> list:
    return [describe(v) for v in values]
