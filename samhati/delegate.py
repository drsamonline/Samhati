"""Delegate: several tasks at once, each in its own copy of the tree.

An agent that works one task at a time wastes the only resource that matters when a change
spans five files — wall clock. But parallel agents editing one directory corrupt each
other, and an agent that merges its own work is an agent that ships conflicts silently.

So the design is deliberately narrow:

  one git worktree per task      — no interleaved edits, no shared index
  one session, one gate each     — the same permissions, the same refusals
  a report, never a merge        — you read the diff and decide

Nothing here merges. Nothing here pushes. A worktree is cheap; a bad merge is not.
"""
from __future__ import annotations

import concurrent.futures
import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import agent as agent_mod, config as config_mod, gates, providers
from . import session as session_mod

MAX_CONCURRENCY = 4
DEFAULT_CONCURRENCY = 3


class Task:
    def __init__(self, tid: str, prompt: str):
        self.id = tid
        self.prompt = prompt


def _git(root: Path, *args: str, timeout: int = 30) -> tuple:
    try:
        out = subprocess.run(["git", *args], cwd=str(root), capture_output=True,
                             text=True, timeout=timeout)
        return out.returncode, (out.stdout or "") + (out.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)


def is_repo(root: Path) -> bool:
    code, _ = _git(Path(root), "rev-parse", "--git-dir")
    return code == 0


def prepare(root: Path, tasks: List[Task], folder: Optional[Path] = None) -> List[dict]:
    """One isolated working copy per task: a git worktree where possible, a copy otherwise."""
    root = Path(root)
    base = Path(folder or (root / ".samhati" / "delegate"))
    base.mkdir(parents=True, exist_ok=True)
    repo = is_repo(root)
    prepared = []
    for task in tasks:
        target = base / task.id
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        if repo:
            code, out = _git(root, "worktree", "add", "--detach", str(target), "HEAD")
            if code != 0:
                prepared.append({"task": task, "path": None, "kind": "worktree",
                                 "error": out.strip()[:200]})
                continue
            kind = "worktree"
        else:
            try:
                shutil.copytree(root, target,
                                ignore=shutil.ignore_patterns(".git", ".samhati",
                                                              "node_modules", "__pycache__"))
            except OSError as e:
                prepared.append({"task": task, "path": None, "kind": "copy",
                                 "error": str(e)[:200]})
                continue
            kind = "copy"
        prepared.append({"task": task, "path": target, "kind": kind, "error": None})
    return prepared


def _diff(path: Path) -> Dict[str, Any]:
    """Everything the task changed, including files it created.

    `git diff` says nothing about an untracked file, so a subagent that only adds files
    used to report "no changes". An intent-to-add makes new files visible to the diff,
    and `status --porcelain` is the authoritative list.
    """
    _git(path, "add", "-A", "-N")            # intent-to-add: untracked files become diffable
    # The agent's own session and undo files are not part of the task's work.
    exclude = [":(exclude).samhati", ":(exclude).samhati/**"]
    _, stat = _git(path, "diff", "--stat", "--", ".", *exclude)
    _, patch = _git(path, "diff", "--", ".", *exclude)
    _, status = _git(path, "status", "--porcelain")
    files = []
    for line in status.splitlines():
        if len(line) > 3:
            name = line[3:].strip()
            if name.startswith(".samhati/"):
                continue
            files.append(name)
    return {"files": files, "stat": stat.strip()[:2000], "patch": patch[:20000]}


def run_one(entry: dict, cfg: Dict[str, Any], provider_id: Optional[str],
            model: Optional[str], max_steps: Optional[int]) -> dict:
    task: Task = entry["task"]
    started = time.time()
    if entry.get("error"):
        return {"id": task.id, "ok": False, "status": "not-started", "reason": entry["error"],
                "seconds": 0, "path": str(entry.get("path") or "")}
    root = Path(entry["path"])
    specs = config_mod.provider_specs(cfg)
    spec = config_mod.resolve(dict(cfg, provider=provider_id or cfg.get("provider")), specs)
    if spec is None:
        return {"id": task.id, "ok": False, "status": "no-provider",
                "reason": "no provider resolved for the subagent", "seconds": 0,
                "path": str(root)}
    try:
        provider = providers.build(spec, model if model not in (None, "auto") else None)
        # A subagent never asks: an unanswered question in a parallel run is a hang.
        gate = gates.Gate(cfg.get("permissions"), prompter=None,
                          deny_paths=cfg.get("deny_paths"))
        sess = session_mod.Session(root=root / ".samhati", task=task.prompt,
                                   provider=spec["id"], model=getattr(provider, "model", ""))
        ag = agent_mod.Agent(provider, root=root, cfg=cfg, gate=gate, session=sess)
        result = ag.run(task.prompt, max_steps=max_steps)
        diff = _diff(root)
        return {"id": task.id, "ok": result["status"] == "done",
                "status": result["status"], "text": result["text"][:1200],
                "seconds": round(time.time() - started, 1),
                "steps": result["session"].get("steps"),
                "writes": result["session"].get("writes"),
                "verified": result["session"].get("verified"),
                "cost_usd": result["session"].get("cost_usd"),
                "tokens": result["session"].get("tokens"),
                "files": diff["files"], "stat": diff["stat"], "patch": diff["patch"],
                "path": str(root)}
    except Exception as e:                                  # noqa: BLE001
        return {"id": task.id, "ok": False, "status": "error",
                "reason": "%s: %s" % (type(e).__name__, e),
                "seconds": round(time.time() - started, 1), "path": str(root)}


def delegate(root: Optional[Path] = None, prompts: Optional[List[str]] = None,
             cfg: Optional[Dict[str, Any]] = None, provider_id: Optional[str] = None,
             model: Optional[str] = None, concurrency: int = DEFAULT_CONCURRENCY,
             max_steps: Optional[int] = None, clean: bool = False) -> Dict[str, Any]:
    """Run each prompt in its own tree, in parallel, and report. Never merge."""
    root = Path(root or Path.cwd())
    cfg = cfg if cfg is not None else config_mod.load()
    prompts = [p for p in (prompts or []) if p and p.strip()]
    if not prompts:
        return {"tasks": [], "summary": {"total": 0, "ok": 0}, "error": "no tasks given"}
    tasks = [Task("t%d" % (i + 1), p.strip()) for i, p in enumerate(prompts)]
    prepared = prepare(root, tasks)
    workers = max(1, min(int(concurrency or DEFAULT_CONCURRENCY), MAX_CONCURRENCY, len(tasks)))
    results: List[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(run_one, entry, cfg, provider_id, model, max_steps)
                   for entry in prepared]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())
    results.sort(key=lambda r: r["id"])
    ok = [r for r in results if r.get("ok")]
    report = {"tasks": results,
              "summary": {"total": len(results), "ok": len(ok),
                          "failed": len(results) - len(ok),
                          "concurrency": workers,
                          "seconds": round(sum(r.get("seconds") or 0 for r in results), 1)},
              "base": str(root / ".samhati" / "delegate")}
    if clean:
        cleanup(root, results)
        report["cleaned"] = True
    return report


def cleanup(root: Path, results: List[dict]) -> None:
    root = Path(root)
    for r in results:
        path = Path(r.get("path") or "")
        if not path.is_dir():
            continue
        if is_repo(root):
            _git(root, "worktree", "remove", "--force", str(path))
        shutil.rmtree(path, ignore_errors=True)
    _git(root, "worktree", "prune")


def render(report: Dict[str, Any]) -> str:
    tasks = report.get("tasks") or []
    if not tasks:
        return report.get("error") or "no tasks"
    s = report["summary"]
    rows = ["%d task(s): %d done, %d not done, %d at a time, %.1fs total" % (
        s["total"], s["ok"], s["failed"], s["concurrency"], s["seconds"]), ""]
    for t in tasks:
        mark = "done" if t.get("ok") else "----"
        rows.append("  %-4s %-4s %-12s %s" % (mark, t["id"], t.get("status", "?"),
                                              (t.get("text") or t.get("reason") or "")[:70]))
        if t.get("files"):
            rows.append("        files: " + ", ".join(t["files"][:8]))
        if t.get("verified") is False:
            rows.append("        verified: False — the tests did not pass")
        if t.get("cost_usd") is not None:
            rows.append("        cost: ~$%.4f" % t["cost_usd"])
    rows += ["", "Each task ran in its own tree under %s." % report.get("base", ".samhati/delegate"),
             "Nothing was merged and nothing was pushed. Read the diffs, then apply what you want.",
             "Remove the trees with: samhati delegate --clean"]
    return "\n".join(rows)


def to_json(report: Dict[str, Any]) -> str:
    return json.dumps(report, indent=2, default=str)
