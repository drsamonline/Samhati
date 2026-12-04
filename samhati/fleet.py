"""Awareness of the estate, not just the current folder.

Reads the machine-readable truth other tools publish — a registry-style
repos.json/deps.json/catalog.json if one is present — and falls back to the
local git remote. This is what lets `samhati fleet` answer "what am I part of"
without a network call.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

CANDIDATES = ["registry", "forge", "drsamonline"]


def _git(root: Path, *args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, timeout=10)
        return (out.stdout or "").strip()
    except Exception:
        return ""


def local(root: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(root or Path.cwd())
    return {
        "root": str(root),
        "remote": _git(root, "remote", "get-url", "origin"),
        "branch": _git(root, "branch", "--show-current"),
        "dirty": bool(_git(root, "status", "--porcelain")),
        "last_commit": _git(root, "log", "-1", "--pretty=%h %s"),
        "top_level": sorted(p.name for p in root.iterdir() if not p.name.startswith("."))[:40]
        if root.is_dir() else [],
    }


def find_registry(start: Optional[Path] = None, extra: Optional[List[str]] = None) -> Optional[Path]:
    """Look for a registry checkout beside the project, or where config says."""
    here = Path(start or Path.cwd()).resolve()
    for base in [here] + list(here.parents)[:4]:
        for name in (extra or []) + CANDIDATES:
            cand = base / name / "repos.json"
            if cand.is_file():
                return cand
    return None


def load(registry_path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(registry_path) if registry_path else find_registry()
    out: Dict[str, Any] = {"registry": str(path) if path else None, "repos": [], "kits": [], "counts": {}}
    if not path or not path.is_file():
        return out
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    repos = data if isinstance(data, list) else (data.get("repos") or data.get("items") or [])
    out["repos"] = repos
    out["counts"]["repos"] = len(repos)
    deps = path.parent / "deps.json"
    if deps.is_file():
        try:
            d = json.loads(deps.read_text(encoding="utf-8"))
            out["kits"] = d if isinstance(d, list) else (d.get("kits") or [])
            out["counts"]["kits"] = len(out["kits"])
        except (OSError, ValueError):
            pass
    return out


def summary() -> str:
    info = local()
    fleet = load()
    lines = [
        "project   %s" % info["root"],
        "remote    %s" % (info["remote"] or "(none)"),
        "branch    %s%s" % (info["branch"] or "(detached)", "  [dirty]" if info["dirty"] else ""),
        "commit    %s" % (info["last_commit"] or "(none)"),
    ]
    if fleet["registry"]:
        lines.append("registry  %s" % fleet["registry"])
        lines.append("estate    %s repos, %s kits" % (
            fleet["counts"].get("repos", 0), fleet["counts"].get("kits", 0)))
    else:
        lines.append("registry  not found (set fleet.registry in samhati.json to point at one)")
    return "\n".join(lines)
