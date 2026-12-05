"""Impact: what else does this change touch?

An agent edits a file, runs the one test next to it, and declares victory. The bug
ships because nothing asked "who imports this?". This builds the import graph from
the source itself — no LSP, no index server — and answers three questions:

  dependents(files)      everything that transitively imports these files
  affected_tests(files)  the test files that would catch a break
  plan(files)            a one-screen brief to read before editing
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set

from .paths import rel as rel_posix

TEST_HINT = re.compile(r"(?:^|/)(?:tests?|spec|__tests__)/|(?:^|/)test_[^/]*$|[._-](?:test|spec)\.[a-z]+$", re.I)


def _is_test(rel: str) -> bool:
    return bool(TEST_HINT.search(rel))


# [ \t] rather than \s: a greedy \s lets one `from x import y` swallow the rest of
# the file, which silently produced an import graph with one edge and no others.
RE_PY_FROM = re.compile(r"^[ \t]*from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+\(?([\w,.* \t]+)\)?", re.M)
RE_PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w.]+(?:[ \t]+as[ \t]+\w+)?(?:[ \t]*,[ \t]*[\w.]+)*)", re.M)


def _python_targets(text: str) -> List[str]:
    """Python imports, including the two forms a generic regex always misses:
    `from . import risk` and `from .risk import classify`."""
    out: List[str] = []
    for m in RE_PY_FROM.finditer(text):
        dots, module, names = m.group(1) or "", m.group(2) or "", m.group(3) or ""
        base = dots + module
        out.append(base or ".")
        for name in re.split(r"[,\t ]+", names):
            name = name.strip().split(" as ")[0].strip()
            if not name or name == "*":
                continue
            out.append(base + ("." if module else "") + name)
    for m in RE_PY_IMPORT.finditer(text):
        for part in m.group(1).split(","):
            target = part.strip().split(" as ")[0].strip()
            if target:
                out.append(target)
    return out


def _resolve_python_relative(target: str, importer: Path, root: Path) -> Optional[str]:
    dots = len(target) - len(target.lstrip("."))
    rest = target.lstrip(".")
    base = importer.parent
    for _ in range(max(0, dots - 1)):
        base = base.parent
    parts = [p for p in rest.split(".") if p]
    if parts:
        return _resolve_python(".".join(parts), base, root)
    # `from . import x` resolved against the package itself
    for cand in (base / "__init__.py",):
        if cand.is_file():
            return rel_posix(cand, root)
    return None


@lru_cache(maxsize=64)
def _compiled(patterns: tuple):
    """Compile each language's import patterns once.

    The patterns come from a static table, so compiling them per file is pure waste —
    and it was: `re.compile` inside the per-file loop, which is what our own performance
    scan flagged in this file.
    """
    out = []
    for pattern in patterns:
        try:
            # samhati:ignore py-regex-compile — compiled once per language and cached;
            # the loop is over a static table of eight patterns, not over files
            out.append(re.compile(pattern))
        except re.error:
            continue
    return tuple(out)


def _imports_of(path: Path, lang_id: str, root: Path) -> List[str]:
    from . import lang
    spec = lang.LANGS.get(lang_id)
    if not spec:
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if lang_id == "python":
        return _python_targets(text)[:200]
    found: List[str] = []
    for rx in _compiled(tuple(spec.get("imports") or ())):
        for m in rx.finditer(text):
            target = next((g for g in m.groups() if g), None)
            if target:
                found.append(target)
    return found[:200]


def _resolve_python(dotted: str, base_dir: Path, project_root: Optional[Path] = None) -> Optional[str]:
    """Resolve a dotted module path against `base_dir`, reporting paths from the project root."""
    project_root = Path(project_root or base_dir)
    parts = [p for p in dotted.split(".") if p]
    for cut in range(len(parts), 0, -1):
        base = base_dir.joinpath(*parts[:cut])
        for cand in (base.with_suffix(".py"), base / "__init__.py", base.with_suffix(".pyi")):
            if cand.is_file():
                return rel_posix(cand, project_root)
    return None


def _resolve_path(target: str, importer: Path, root: Path) -> Optional[str]:
    if not target.startswith("."):
        return None
    base = (importer.parent / target)
    for suffix in ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py", ".vue", ".svelte"):
        cand = Path(str(base) + suffix)
        if cand.is_file():
            return rel_posix(cand, root)
    for index in ("index.ts", "index.js", "index.tsx", "__init__.py", "mod.rs"):
        cand = base / index
        if cand.is_file():
            return rel_posix(cand, root)
    return None


def build_graph(root: Optional[Path] = None, limit: int = 4000) -> Dict[str, Set[str]]:
    """file -> the project files it imports (unresolvable imports are dropped)."""
    from . import context, lang
    root = Path(root or Path.cwd())
    graph: Dict[str, Set[str]] = {}
    for path in context.walk(root, limit=limit):
        lid = lang.lang_of(path)
        if not lid:
            continue
        rel = rel_posix(path, root)
        edges: Set[str] = set()
        for target in _imports_of(path, lid, root):
            resolved = None
            if lid == "python":
                if target.startswith("."):
                    resolved = _resolve_python_relative(target, path, root)
                else:
                    resolved = _resolve_python(target, root, root)
            else:
                resolved = _resolve_path(target, path, root)
            if resolved and resolved != rel:
                edges.add(resolved)
        graph[rel] = edges
    return graph


def reverse_graph(graph: Dict[str, Set[str]]) -> Dict[str, Set[str]]:
    rev: Dict[str, Set[str]] = {k: set() for k in graph}
    for src, targets in graph.items():
        for t in targets:
            rev.setdefault(t, set()).add(src)
    return rev


def dependents(graph: Dict[str, Set[str]], files: Sequence[str], depth: int = 5) -> List[str]:
    rev = reverse_graph(graph)
    seen: Set[str] = set()
    frontier = [f for f in files if f in rev or f in graph]
    for _ in range(max(1, depth)):
        nxt: List[str] = []
        for f in frontier:
            for parent in rev.get(f, ()):
                if parent not in seen and parent not in files:
                    seen.add(parent)
                    nxt.append(parent)
        if not nxt:
            break
        frontier = nxt
    return sorted(seen)


def affected_tests(graph: Dict[str, Set[str]], files: Sequence[str], depth: int = 5) -> List[str]:
    direct = [f for f in files if _is_test(f)]
    impacted = dependents(graph, files, depth)
    tests = {f for f in impacted if _is_test(f)}
    tests.update(direct)
    # a module with no importer still has a conventionally-named test
    for f in files:
        stem = Path(f).stem.replace("test_", "").replace("_test", "")
        for candidate in graph:
            if _is_test(candidate) and stem and stem in Path(candidate).stem:
                tests.add(candidate)
    return sorted(tests)


def plan(root: Optional[Path] = None, files: Optional[Sequence[str]] = None,
         depth: int = 5) -> str:
    root = Path(root or Path.cwd())
    if not files:
        return "no files given"
    graph = build_graph(root)
    deps = dependents(graph, files, depth)
    tests = affected_tests(graph, files, depth)
    rows = ["Editing: " + ", ".join(files)]
    rows.append("")
    if tests:
        rows.append("Tests that can catch a break here (%d):" % len(tests))
        rows += ["  " + t for t in tests[:20]]
    else:
        rows.append("No test in this repository imports or names these files.")
    rows.append("")
    if deps:
        rows.append("Transitively depends on them (%d):" % len(deps))
        rows += ["  " + d for d in deps[:25]]
        if len(deps) > 25:
            rows.append("  ... and %d more" % (len(deps) - 25))
    else:
        rows.append("Nothing imports them — a leaf, or the graph could not resolve the imports.")
    rows.append("")
    rows.append("Read the first two tests before you change the file, then run them, not just the one nearby.")
    return "\n".join(rows)


def files_touching(root: Path, pattern: str) -> List[str]:
    root = Path(root)
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in {".git", "node_modules", "__pycache__", "dist", "build", "target"}]
        for name in filenames:
            if pattern in name:
                out.append(rel_posix(Path(dirpath) / name, root))
    return sorted(out)
