"""The agent's knowledge of the repository it is standing in.

Three cheap things, no embeddings and no network:

  index     an inverted index over the working tree, tf-idf ranked, with prefix
            and fuzzy (edit-distance 1) matching — search-kit's approach
  map       a symbol outline per file, so the model sees structure instead of
            raw bytes — the idea aider's repo map uses, without tree-sitter
  compact   keep the transcript inside the token budget by dropping the oldest
            tool output first, never the system prompt or the original ask
"""
from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .paths import rel as rel_posix

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", "target", ".next", ".nuxt", ".cache", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", "coverage", ".idea", ".vscode-test",
    "vendor", "Pods", ".terraform", "site-packages",
}
#: Derived from the language table, so a language cannot be "detected" and also
#: unreadable. Five were: `.r`, `.jl`, `.hs`, `.scala` and `.zig` were mapped by
#: `lang_of` and skipped by every engine that reads files.
TEXT_EXT = set(__import__("samhati.lang", fromlist=["EXT_TO_LANG"]).EXT_TO_LANG) | {
    ".json", ".jsonc", ".mdx", ".txt", ".yml", ".yaml", ".toml", ".ini", ".cfg",
    ".scss", ".sass", ".less", ".vim", ".h", ".hpp", ".cxx", ".mjs", ".cjs", ".jsx",
    ".bash", ".zsh", ".ps1", ".gitignore", ".env.example",
}
MAX_FILE_BYTES = 400_000
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{1,40}")

SYMBOL_PATTERNS = [
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?def\s+([A-Za-z_]\w*)"),
    re.compile(r"^\s*class\s+([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?\("),
    re.compile(r"^\s*(?:export\s+)?(?:pub\s+)?(?:fn|struct|enum|trait|impl)\s+([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:fun|func|void|int|String)\s+([A-Za-z_]\w*)"),
]


def is_text(path: Path) -> bool:
    if path.suffix.lower() in TEXT_EXT:
        return True
    return path.suffix == ""


def load_ignore(root: Path) -> List[str]:
    patterns: List[str] = []
    for name in (".gitignore", ".samhatiignore"):
        f = root / name
        if f.is_file():
            try:
                for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and not line.startswith("!"):
                        patterns.append(line.rstrip("/"))
            except OSError:
                pass
    return patterns


def ignored(rel: str, patterns: Sequence[str]) -> bool:
    import fnmatch
    for p in patterns:
        if fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(rel, p + "/*") or rel.startswith(p + "/"):
            return True
    return False


def walk(root: Path, limit: int = 20000) -> List[Path]:
    root = Path(root)
    patterns = load_ignore(root)
    out: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".git")]
        for name in filenames:
            p = Path(dirpath) / name
            try:
                rel = str(p.relative_to(root))
            except ValueError:
                continue
            if ignored(rel, patterns) or not is_text(p):
                continue
            out.append(p)
            if len(out) >= limit:
                return out
    return out


def tokens(text: str) -> List[str]:
    return [w.lower() for w in WORD.findall(text)]


def estimate_tokens(text: str) -> int:
    """A deliberately pessimistic estimate: 3.5 chars per token."""
    return int(len(text or "") / 3.5) + 1


def _ed1(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = 0
    edits = 0
    while i < len(a) and j < len(b):
        if a[i] != b[j]:
            edits += 1
            if edits > 1:
                return False
            if len(a) == len(b):
                i += 1
            j += 1
        else:
            i += 1
            j += 1
    return True


class RepoIndex:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.postings: Dict[str, Dict[str, int]] = {}
        self.lengths: Dict[str, int] = {}
        self.symbols: Dict[str, List[str]] = {}
        self.files: List[str] = []
        self.built = False

    def build(self, limit: int = 20000) -> "RepoIndex":
        for path in walk(self.root, limit=limit):
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = rel_posix(path, self.root)
            words = tokens(text)
            if not words:
                continue
            self.files.append(rel)
            self.lengths[rel] = len(words)
            for w in set(words):
                self.postings.setdefault(w, {})[rel] = words.count(w)
            syms = []
            for line in text.splitlines()[:4000]:
                for pat in SYMBOL_PATTERNS:
                    m = pat.match(line)
                    if m:
                        syms.append(m.group(1))
                        break
            self.symbols[rel] = syms[:120]
        self.built = True
        return self

    def search(self, query: str, k: int = 8) -> List[Dict[str, object]]:
        if not self.built:
            self.build()
        q = tokens(query)
        if not q:
            return []
        n = max(1, len(self.files))
        scores: Dict[str, float] = {}
        for term in q:
            hits = dict(self.postings.get(term) or {})
            for word in self.postings:
                if word != term and (word.startswith(term) or (len(term) > 3 and _ed1(term, word))):
                    for f, c in self.postings[word].items():
                        hits[f] = hits.get(f, 0) + c // 2
            for f, count in hits.items():
                tf = count / max(1, self.lengths.get(f, 1))
                idf = math.log(1 + n / max(1, len(self.postings.get(term) or {term: 1})))
                scores[f] = scores.get(f, 0.0) + tf * idf
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:k]
        return [{"path": f, "score": round(s, 4), "symbols": self.symbols.get(f, [])[:8]}
                for f, s in ranked]

    def outline(self, limit_files: int = 40) -> str:
        if not self.built:
            self.build()
        lines = []
        for rel in self.files[:limit_files]:
            syms = self.symbols.get(rel) or []
            if syms:
                lines.append("%s: %s" % (rel, ", ".join(syms[:14])))
        return "\n".join(lines)


def compact(messages: List[dict], budget_tokens: int = 60000) -> Tuple[List[dict], int]:
    """Trim the transcript to budget. Returns (messages, tokens_saved)."""
    def total(ms: List[dict]) -> int:
        return sum(estimate_tokens(str(m.get("content") or "")) for m in ms)

    before = total(messages)
    if before <= budget_tokens:
        return messages, 0

    out = list(messages)
    # Drop the oldest tool results first: they are the biggest and the stalest.
    for i, m in enumerate(out):
        if total(out) <= budget_tokens:
            break
        if m.get("role") == "tool" and len(str(m.get("content") or "")) > 400:
            out[i] = dict(m)
            out[i]["content"] = "[elided to fit the context budget — re-read the file if you need it]"
    # Then shorten older assistant messages, never the system prompt or the last two turns.
    for i, m in enumerate(out):
        if total(out) <= budget_tokens:
            break
        if i < len(out) - 2 and m.get("role") == "assistant" and len(str(m.get("content") or "")) > 800:
            out[i] = dict(m)
            out[i]["content"] = str(m["content"])[:800] + "\n[...truncated]"
    return out, before - total(out)
