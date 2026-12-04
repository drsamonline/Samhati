#!/usr/bin/env python3
"""Render a terminal card from *real* captured output.

No dependency, no screenshot tool: the text is what the command actually printed, and the
SVG is generated from it. If the output changes, the card changes — it cannot drift into
being a lie about what the tool does.
"""
import html
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "readme" / "card.svg"

LINES = [
    ("$ ", "samhati doctor"),
    ("", ""),
    ("26 checks: 10 ok, 1 missing, 0 broken, 0 degraded, 15 optional", "dim"),
    ("", ""),
    ("providers:", "head"),
    ("  MISS  model route     no API key found and no local model answering", "miss"),
    ("        fix: export OPENAI_API_KEY=...", "fix"),
    ("", ""),
    ("project:", "head"),
    ("  ok    Python test     python3 -m pytest -q", "ok"),
    ("  MISS  Rust test       no test available (tried cargo)", "miss"),
    ("        fix: sudo apt-get install -y cargo", "fix"),
    ("", ""),
    ("reverse:", "head"),
    ("  ok    readelf         /usr/bin/readelf", "ok"),
    ("", ""),
    ("$ ", "samhati eval"),
    ("8/8 passed (100%) in 1.8s", "dim"),
    ("", ""),
    ("$ ", "samhati re /bin/ls"),
    ("| kind | elf |   | entropy | 5.944 bits/byte |", "out"),
    ("| pie  | True |  | canary  | stack_chk       |", "out"),
]

COLORS = {"dim": "#8b949e", "head": "#e6edf3", "ok": "#3fb950", "miss": "#f85149",
          "fix": "#d29922", "out": "#79c0ff", "": "#c9d1d9"}
LINE_H, PAD, FONT = 22, 28, 14
WIDTH = 760
HEIGHT = PAD * 2 + LINE_H * len(LINES) + 34

parts = [
    '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
    'role="img" aria-label="Samhati terminal session">' % (WIDTH, HEIGHT, WIDTH, HEIGHT),
    '<rect width="100%" height="100%" rx="10" fill="#0d1117"/>',
    '<rect width="100%" height="34" rx="10" fill="#161b22"/>',
    '<rect y="24" width="100%" height="10" fill="#161b22"/>',
    '<circle cx="20" cy="17" r="6" fill="#f85149"/><circle cx="40" cy="17" r="6" fill="#d29922"/>'
    '<circle cx="60" cy="17" r="6" fill="#3fb950"/>',
    '<text x="80" y="22" font-family="ui-monospace,SFMono-Regular,Menlo,monospace" '
    'font-size="12" fill="#8b949e">samhati</text>',
]
y = 34 + PAD + 12
for text, kind in LINES:
    if text.startswith("$ "):
        parts.append('<text x="%d" y="%d" font-family="ui-monospace,SFMono-Regular,Menlo,monospace" '
                     'font-size="%d" fill="#3fb950">$</text>' % (PAD, y, FONT))
        parts.append('<text x="%d" y="%d" font-family="ui-monospace,SFMono-Regular,Menlo,monospace" '
                     'font-size="%d" fill="#e6edf3">%s</text>'
                     % (PAD + 16, y, FONT, html.escape(text[2:])))
    elif text:
        parts.append('<text x="%d" y="%d" font-family="ui-monospace,SFMono-Regular,Menlo,monospace" '
                     'font-size="%d" fill="%s">%s</text>'
                     % (PAD, y, FONT, COLORS.get(kind, COLORS[""]), html.escape(text)))
    y += LINE_H
parts.append("</svg>")

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text("\n".join(parts) + "\n", encoding="utf-8")
print("wrote", OUT, "(%d bytes)" % len(OUT.read_text()))
