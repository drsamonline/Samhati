"""Live evals: the same tasks, driven by a real model, under a hard cost cap.

The deterministic suite measures the harness. This measures the model — whether it picks
the right tool, edits the exact string, recovers from a failing verify, and how many steps
and tokens that took.

Three rules, because this is the one part of Samhati that spends money:

1. **No cap, no run.** `--max-cost` is required. There is no default, because a default is
   how a benchmark quietly costs someone fifty dollars.
2. **The cap is checked after every task**, not estimated at the start. An estimate of
   tokens is a guess; accumulated cost from real usage is not.
3. **An unpriced model cannot be capped**, so it is refused unless you say otherwise. A cap
   that silently does not apply is worse than no cap.

Results are non-deterministic by nature: one run per task tells you almost nothing, which
is why `--runs` exists and the report shows a rate rather than a tick.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import agent as agent_mod, config as config_mod, cost as cost_mod
from . import evals, gates, providers, session as session_mod, skills as skills_mod

BASELINE = "evals/baseline-live.json"
DEFAULT_RUNS = 3
MAX_RUNS = 10


def _provider_for(cfg: Dict[str, Any], provider_id: Optional[str], model: Optional[str]):
    specs = config_mod.provider_specs(cfg)
    spec = config_mod.resolve(dict(cfg, provider=provider_id or cfg.get("provider")), specs)
    if spec is None:
        return None, None, "no provider resolved — set a key, or point SAMHATI_PROVIDER at one"
    try:
        provider = providers.build(spec, model if model not in (None, "auto") else None)
    except Exception as e:                                  # noqa: BLE001
        return None, spec, "%s: %s" % (type(e).__name__, e)
    return provider, spec, ""


def preflight(cfg: Dict[str, Any], provider_id: Optional[str], model: Optional[str],
              max_cost: Optional[float], allow_unpriced: bool) -> Dict[str, Any]:
    """Everything that must be true before a single token is spent."""
    provider, spec, error = _provider_for(cfg, provider_id, model)
    if provider is None:
        return {"ok": False, "error": error}
    resolved_model = model if model not in (None, "auto") else getattr(provider, "model", "")
    price = cost_mod.price_for(resolved_model, spec.get("id", ""),
                               ((cfg.get("cost") or {}).get("prices")) or {})
    if max_cost is None:
        return {"ok": False, "provider": spec.get("id"), "model": resolved_model,
                "error": "refusing to run without --max-cost: this spends real money, "
                         "and a default cap is how a benchmark quietly costs someone $50"}
    if price is None and not allow_unpriced:
        return {"ok": False, "provider": spec.get("id"), "model": resolved_model,
                "error": "no list price for %r, so the cap cannot be enforced. Add it under "
                         "cost.prices, or pass --allow-unpriced to accept an unenforced cap"
                         % resolved_model}
    return {"ok": True, "provider": spec.get("id"), "model": resolved_model,
            "priced": price is not None, "max_cost": max_cost}


def plan(task_ids: Optional[List[str]], runs: int, max_cost: float,
         model: str, provider: str) -> str:
    tasks = [t for t in evals.TASKS if not task_ids or t.id in task_ids]
    rows = ["live eval plan", "",
            "  provider   %s" % provider,
            "  model      %s" % model,
            "  tasks      %d" % len(tasks),
            "  runs each  %d" % runs,
            "  total runs %d" % (len(tasks) * runs),
            "  cost cap   ~$%.4f (checked after every task)" % max_cost, ""]
    rows.append("  tasks: " + ", ".join(t.id for t in tasks))
    rows += ["",
             "  The cap is enforced from real usage, so the run stops when it is reached.",
             "  Results are non-deterministic: one run per task is not a measurement.",
             "", "  Nothing has been spent yet. Re-run with --yes to start."]
    return "\n".join(rows)


def run_one(task, provider, cfg: Dict[str, Any], model: str) -> Dict[str, Any]:
    tmp = Path(tempfile.mkdtemp(prefix="samhati-live-"))
    root = tmp / "repo"
    root.mkdir()
    evals._materialise(root, task.files)
    started = time.time()
    try:
        gate = gates.Gate(task.permissions, prompter=None,
                          deny_paths=cfg.get("deny_paths"))
        sess = session_mod.Session(root=root / ".samhati", task=task.prompt,
                                   provider="live", model=model)
        ag = agent_mod.Agent(provider, root=root, cfg=cfg, gate=gate, session=sess,
                             skills=skills_mod.SkillLibrary([]))
        result = ag.run(task.prompt, max_steps=task.max_steps)
        passed, why = task.check(evals.Ctx(root, result, ag, []))
        summary = result.get("session") or {}
        return {"task": task.id, "passed": bool(passed), "why": why,
                "steps": summary.get("steps", 0),
                "tokens": summary.get("tokens") or {},
                "cost_usd": summary.get("cost_usd"),
                "seconds": round(time.time() - started, 1)}
    except Exception as e:                                  # noqa: BLE001
        return {"task": task.id, "passed": False, "why": "the run raised",
                "error": "%s: %s" % (type(e).__name__, e), "steps": 0,
                "tokens": {}, "cost_usd": 0.0,
                "seconds": round(time.time() - started, 1)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(task_ids: Optional[List[str]] = None, runs: int = DEFAULT_RUNS,
        max_cost: float = 0.0, provider_id: Optional[str] = None,
        model: Optional[str] = None, cfg: Optional[Dict[str, Any]] = None,
        allow_unpriced: bool = False) -> Dict[str, Any]:
    """Run every task `runs` times against a real model, stopping at the cap."""
    cfg = cfg if cfg is not None else config_mod.load()
    ready = preflight(cfg, provider_id, model, max_cost, allow_unpriced)
    if not ready["ok"]:
        return {"ok": False, "error": ready["error"], "results": [], "summary": {}}
    provider, spec, error = _provider_for(cfg, provider_id, model)
    if provider is None:
        return {"ok": False, "error": error, "results": [], "summary": {}}

    tasks = [t for t in evals.TASKS if not task_ids or t.id in task_ids]
    runs = max(1, min(int(runs), MAX_RUNS))
    results: List[Dict[str, Any]] = []
    spent = 0.0
    capped = False

    for task in tasks:
        for index in range(runs):
            if spent >= max_cost:
                capped = True
                results.append({"task": task.id, "passed": False, "steps": 0,
                                "tokens": {}, "cost_usd": 0.0, "seconds": 0.0,
                                "why": "not run — the cap of $%.4f was reached" % max_cost,
                                "skipped": True})
                continue
            outcome = run_one(task, provider, cfg, ready["model"])
            outcome["run"] = index + 1
            results.append(outcome)
            spent += float(outcome.get("cost_usd") or 0.0)
        if spent >= max_cost:
            capped = True

    return {"ok": True, "results": results, "capped": capped, "spent": round(spent, 6),
            "max_cost": max_cost, "provider": ready["provider"], "model": ready["model"],
            "summary": summarise(results, runs)}


def summarise(results: List[Dict[str, Any]], runs: int) -> Dict[str, Any]:
    by_task: Dict[str, List[Dict[str, Any]]] = {}
    for r in results:
        by_task.setdefault(r["task"], []).append(r)
    rows = []
    for task, items in by_task.items():
        ran = [i for i in items if not i.get("skipped")]
        passed = [i for i in ran if i.get("passed")]
        rows.append({
            "task": task,
            "runs": len(ran),
            "passed": len(passed),
            "rate": round(len(passed) / len(ran), 3) if ran else 0.0,
            "mean_steps": round(sum(i.get("steps", 0) for i in ran) / len(ran), 1) if ran else 0,
            "mean_cost": round(sum(float(i.get("cost_usd") or 0) for i in ran)
                               / len(ran), 6) if ran else 0,
        })
    total_ran = [r for r in results if not r.get("skipped")]
    return {"tasks": rows,
            "runs": len(total_ran),
            "passed": sum(1 for r in total_ran if r.get("passed")),
            "rate": round(sum(1 for r in total_ran if r.get("passed"))
                          / len(total_ran), 3) if total_ran else 0.0,
            "spent": round(sum(float(r.get("cost_usd") or 0) for r in results), 6)}


def render(report: Dict[str, Any]) -> str:
    if not report.get("ok"):
        return "live eval refused: %s" % report.get("error")
    summary = report["summary"]
    if not summary.get("runs"):
        return "no runs completed"
    rows = ["%s on %s — %d run(s), %d passed (%.0f%%), ~%s spent"
            % (report["model"], report["provider"], summary["runs"], summary["passed"],
               summary["rate"] * 100, cost_mod.format_usd(summary["spent"])), ""]
    rows.append("  %-24s %5s %8s %7s %8s" % ("task", "runs", "passed", "steps", "cost"))
    for row in summary["tasks"]:
        rows.append("  %-24s %5d %8s %7.1f %8s" % (
            row["task"][:24], row["runs"], "%d/%d" % (row["passed"], row["runs"]),
            row["mean_steps"], cost_mod.format_usd(row["mean_cost"])))
    if report.get("capped"):
        rows += ["", "stopped at the cap of %s — the remaining runs did not happen"
                 % cost_mod.format_usd(report["max_cost"])]
    rows += ["", "A rate over %d run(s) is a signal, not a measurement. Raise --runs for a"
                 " number you can act on." % summary["runs"]]
    return "\n".join(rows)


def save_baseline(report: Dict[str, Any], root: Optional[Path] = None) -> Optional[Path]:
    if not report.get("ok"):
        return None
    path = Path(root or Path.cwd()) / BASELINE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return path


def compare(report: Dict[str, Any], root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    try:
        before = json.loads((Path(root or Path.cwd()) / BASELINE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not report.get("ok"):
        return None
    old = {t["task"]: t["rate"] for t in (before.get("summary") or {}).get("tasks", [])}
    new = {t["task"]: t["rate"] for t in report["summary"]["tasks"]}
    return {"before": before.get("model"), "after": report["model"],
            "improved": [t for t in new if old.get(t) is not None and new[t] > old[t]],
            "worse": [t for t in new if old.get(t) is not None and new[t] < old[t]],
            "before_rate": (before.get("summary") or {}).get("rate"),
            "after_rate": report["summary"]["rate"]}


def render_compare(diff: Dict[str, Any]) -> str:
    rows = ["vs %s: %.0f%% -> %.0f%%" % (diff["before"], (diff["before_rate"] or 0) * 100,
                                         (diff["after_rate"] or 0) * 100)]
    if diff["improved"]:
        rows.append("  improved: " + ", ".join(diff["improved"]))
    if diff["worse"]:
        rows.append("  worse:    " + ", ".join(diff["worse"]))
    if not diff["improved"] and not diff["worse"]:
        rows.append("  no change")
    return "\n".join(rows)


def to_json(report: Dict[str, Any]) -> str:
    return json.dumps(report, indent=2, default=str)
