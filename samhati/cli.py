"""The command line. One binary, no sub-dependencies, works on a bare Python.

    samhati                 set up if needed, then chat
    samhati run "task"      one bounded agent run
    samhati chat            interactive session
    samhati doctor          probe every route and print what actually answered
    samhati mcp             MCP server on stdio
    samhati serve           OpenAI-compatible endpoint
    samhati setup           write a config, detect keys
    samhati init            drop AGENTS.md + skills into this project
    samhati fleet           git state and estate registry
    samhati skills          list / show installed skills
    samhati undo [n]        reverse the last n file mutations
    samhati risk "cmd"      classify a shell command before running it
    samhati verify          run this project's tests
    samhati runs            summarise the evidence log
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__, config as config_mod, fleet, gates, providers, risk as risk_mod
from . import session as session_mod, skills as skills_mod, tools as tools_mod
from .undo import UndoLog

BANNER = """samhati %s — a coding agent whose model is optional and never trusted with execution
""" % __version__


def _print_event(kind: str, kw: Dict[str, Any]) -> None:
    if kind == "delta" and kw.get("text"):
        sys.stdout.write(kw["text"])
        sys.stdout.flush()
    elif kind == "delta_end":
        print()
    elif kind == "text" and kw.get("text"):
        print(kw["text"])
    elif kind == "tool":
        args = kw.get("args") or {}
        brief = ", ".join("%s=%s" % (k, _short(v)) for k, v in args.items())
        print("  -> %s(%s)" % (kw.get("name"), brief[:160]), flush=True)
    elif kind == "result":
        first = str(kw.get("result") or "").splitlines()
        head = first[0][:180] if first else ""
        more = " (+%d lines)" % (len(first) - 1) if len(first) > 1 else ""
        print("     %s%s" % (head, more), flush=True)
    elif kind == "verify":
        print("  [verify %s] %s" % ("PASS" if kw.get("ok") else "FAIL", kw.get("command")), flush=True)


def _short(v: Any) -> str:
    s = str(v).replace("\n", " ")
    return s[:60] + ("..." if len(s) > 60 else "")


# ---------------------------------------------------------------------------
FREE_TIER = {
    "sui": "local gateway, free tiers verified before use",
    "ollama": "local models, no account",
    "llamacpp": "local models, no account",
    "groq": "free tier with a key",
    "gemini": "free tier with a key",
    "cerebras": "free tier with a key",
    "openrouter": "free models on some routes",
}

SIGNUP = {
    "groq": "console.groq.com", "gemini": "aistudio.google.com/apikey",
    "openrouter": "openrouter.ai/keys", "cerebras": "cloud.cerebras.ai",
    "openai": "platform.openai.com/api-keys", "anthropic": "console.anthropic.com",
    "deepseek": "platform.deepseek.com", "mistral": "console.mistral.ai",
    "together": "api.together.xyz", "xai": "console.x.ai",
}


def cmd_providers(args: argparse.Namespace) -> int:
    cfg = config_mod.load()
    specs = config_mod.provider_specs(cfg)
    rows = []
    for spec in specs:
        pid = spec.get("id", "")
        keyed = bool(spec.get("api_key"))
        local = pid in ("sui", "ollama", "llamacpp")
        rows.append({
            "id": pid, "kind": spec.get("kind", ""),
            "free": FREE_TIER.get(pid, ""),
            "key_env": spec.get("key_env", ""),
            "configured": keyed or local,
            "model": spec.get("model", ""),
            "signup": SIGNUP.get(pid, ""),
        })
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    # two different questions, two different columns: "free" and "ready"
    print("%-12s %-10s %-11s %-24s %s" % ("route", "kind", "free", "state", "model"))
    for row in rows:
        free = "no"
        if row["id"] in ("sui", "ollama", "llamacpp"):
            free = "yes (local)"
        elif row["id"] in FREE_TIER:
            free = "yes (key)"
        state = "ready" if row["configured"] else "needs %s" % row["key_env"]
        print("%-12s %-10s %-11s %-24s %s" % (
            row["id"], row["kind"], free, state[:24], row["model"]))
    print()
    print("free options: %s" % ", ".join(sorted(FREE_TIER)))
    print("to set a key: export GROQ_API_KEY=... (console.groq.com)")
    print("to use two routes, free first: samhati run \"...\" --route sui,openai")
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    cfg = config_mod.load()
    specs = config_mod.provider_specs(cfg)
    live = []
    print(BANNER)
    print("Looking for a route that actually answers...\n")
    for spec in specs:
        if not spec.get("api_key") and spec["id"] not in ("ollama", "llamacpp", "sui"):
            continue
        prov = providers.build(spec, timeout=20)
        result = prov.probe()
        mark = "ok  " if result["ok"] else "  --"
        print("%s %-12s %-34s %s" % (mark, spec["id"], (spec.get("base_url") or "")[:34],
                                     (result.get("text") or result.get("error") or "")[:50]))
        if result["ok"]:
            live.append(spec)
        if len(live) >= 1 and spec["id"] in ("sui", "openai"):
            break
    if not live:
        print("\nNothing answered. Give Samhati one key and it will work — any of these is enough:")
        for s in config_mod.KEY_PROVIDERS:
            if s.get("key_env"):
                print("  export %-22s=...   # %s" % (s["key_env"], s["id"]))
        print("\nOr start sui (`./sui` in the sui repo) and Samhati will find it at 127.0.0.1:8787.")
        return 1
    cfg["provider"] = live[0]["id"]
    cfg.setdefault("model", "auto")
    path = config_mod.save(cfg)
    print("\nPicked %s. Config written to %s" % (live[0]["id"], path))
    print("Try:  samhati run \"summarise this repository's structure\"")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from . import preflight
    cfg = config_mod.load()
    checks = preflight.run(Path.cwd(), cfg=cfg, probe=not args.no_probe)
    if args.json:
        print(json.dumps([c.as_dict() for c in checks], indent=2))
        return 1 if (args.strict and preflight.actionable(checks)) else 0
    print(BANNER, end="")
    print("python %s on %s · %s" % (sys.version.split()[0], sys.platform, Path.cwd()))
    print()
    print(preflight.render(checks, only_problems=args.only_problems))
    todo = preflight.actionable(checks)
    if not todo:
        print("\nNothing missing. Every check that matters is ok.")
        return 0
    print("\n%d check(s) can be fixed:" % len(todo))
    for i, c in enumerate(todo, 1):
        print("  %d. %-26s %s" % (i, c.label, c.fixes[0].command))
    if not args.fix:
        print("\nRun `samhati doctor --fix` to be offered these one at a time.")
        return 1 if args.strict else 0
    return _run_fixes(todo, cfg, assume_yes=args.yes)


def _run_fixes(todo, cfg, assume_yes: bool = False) -> int:
    from . import gates, preflight
    gate = gates.Gate(cfg.get("permissions"), prompter=None)
    gate.grant("exec")
    failed = 0
    for check in todo:
        fix = check.fixes[0]
        print("\n%s — %s" % (check.label, check.detail))
        print("  %s" % fix.command)
        if fix.needs == "manual" or fix.command.startswith("http"):
            print("  manual step, skipped")
            continue
        if not assume_yes:
            try:
                answer = input("  run it? [y/N] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if answer not in ("y", "yes"):
                print("  skipped")
                continue
        print("  running...")
        ok, output = preflight.apply(check, gate=gate)
        if ok and preflight.recheck(check):
            print("  fixed and verified")
        elif ok:
            print("  the command succeeded but the check still fails:")
            print("  " + output.strip().splitlines()[-1][:120] if output.strip() else "  (no output)")
            failed += 1
        else:
            print("  failed: %s" % (output.strip().splitlines()[-1][:160] if output.strip() else "no output"))
            failed += 1
    print("\n%d fix(es) did not verify. Run `samhati doctor` again to see the current state."
          % failed if failed else "\nAll offered fixes verified.")
    return 1 if failed else 0


def _build_chain(cfg, args, interactive):
    """Several routes tried in order: free first, paid as the fallback."""
    from . import agent as agent_mod, providers as providers_mod
    specs = config_mod.provider_specs(cfg)
    wanted = [name.strip() for name in args.route.split(",") if name.strip()]
    resolved = [config_mod.resolve(dict(cfg, provider=name), specs) for name in wanted]
    chain_specs = [spec for spec in resolved if spec]
    if not chain_specs:
        print("none of those routes are configured: %s" % ", ".join(wanted),
              file=sys.stderr)
        print("`samhati doctor` shows what is available.", file=sys.stderr)
        return None
    missing = [n for n in wanted if not any(s.get("id") == n for s in chain_specs)]
    if missing:
        print("not configured, skipping: %s" % ", ".join(missing), file=sys.stderr)
    chain = providers_mod.build_chain(
        chain_specs, args.model,
        on_switch=None if args.json else (lambda a, b: print(
            "route switched: %s -> %s" % (a, b), file=sys.stderr)))
    print("routes: %s" % " -> ".join(spec["id"] for spec in chain_specs), file=sys.stderr)
    return agent_mod.build(cfg, root=Path.cwd(), provider=chain, interactive=interactive,
                           on_event=None if args.json else _print_event)


def cmd_run(args: argparse.Namespace) -> int:
    from . import agent as agent_mod
    cfg = config_mod.load()
    if getattr(args, "context", None):
        cfg = dict(cfg)
        cfg["context_tokens"] = int(args.context)
    if args.yes:
        cfg = _auto_approve(cfg)
    interactive = not args.yes and gates._tty()
    if args.stream is None:
        args.stream = gates._tty()
    try:
        if getattr(args, "route", None):
            ag = _build_chain(cfg, args, interactive)
            if ag is None:
                return 2
        else:
            ag = agent_mod.build(cfg, root=Path.cwd(), provider_id=args.provider,
                                 model=args.model, interactive=interactive,
                                 on_event=None if args.json else _print_event)
        ag.stream = bool(args.stream) and not args.json and ag.provider.supports_stream
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 2
    if not args.json:
        print(BANNER, end="")
        print("provider=%s model=%s\n" % (ag.provider.id, ag.provider.model))
    if args.resume:
        from . import agent as agent_mod2
        state = session_mod.Session.latest_state(Path.cwd())
        if state is None:
            print("no saved session to continue", file=sys.stderr)
            return 2
        res = agent_mod2.resume(ag, state, args.task)
    else:
        res = ag.run(args.task, max_steps=args.steps, verify=not args.no_verify)
    if args.json:
        print(json.dumps({"text": res["text"], "status": res["status"],
                          "session": res["session"]}, indent=2))
    else:
        print("\n---")
        s = res["session"]
        print("status=%s  steps=%s  tool_calls=%s  writes=%s  verified=%s  %ss" % (
            s["status"], s["steps"], s["tool_calls"], s["writes"], s["verified"], s["seconds"]))
        print(_cost_line(s))
        if s["status"] == "unverified":
            print("Not done: the tests did not pass. Undo with `samhati undo`.")
    return 0 if res["status"] == "done" else 1


def _auto_approve(cfg: Dict[str, Any]) -> Dict[str, Any]:
    cfg = dict(cfg)
    perms = dict(cfg.get("permissions") or {})
    perms.update({"read": "allow", "write": "allow", "exec": "allow", "destructive": "deny"})
    cfg["permissions"] = perms
    return cfg


def cmd_chat(args: argparse.Namespace) -> int:
    from . import agent as agent_mod
    cfg = config_mod.load()
    try:
        ag = agent_mod.build(cfg, root=Path.cwd(), provider_id=args.provider, model=args.model,
                             interactive=gates._tty(), on_event=_print_event)
        ag.stream = ag.provider.supports_stream
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(BANNER)
    print("provider=%s model=%s  project=%s" % (ag.provider.id, ag.provider.model, Path.cwd()))
    print("Commands: /undo /verify /skills /quit\n")
    history: List[Dict[str, Any]] = [{"role": "system", "content": ag.system_prompt()}]
    while True:
        try:
            line = input("samhati> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line in ("/quit", "/exit", "/q"):
            break
        if line == "/undo":
            print("\n".join(ag.undo.undo(1)) or "nothing to undo")
            continue
        if line == "/verify":
            ok, cmd, out = tools_mod.run_verification(Path.cwd())
            print("%s (%s)\n%s" % ("PASS" if ok else "FAIL", cmd, out[:4000]))
            continue
        if line == "/skills":
            print(ag.skills.index() or "no skills installed")
            continue
        res = ag.run(line, history=history)
        history = res["messages"]
        print()
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from . import mcp as mcp_mod
    mcp_mod.McpServer(Path.cwd()).serve()
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from . import server as server_mod
    try:
        httpd = server_mod.serve(args.host, args.port)
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 2
    print("samhati serving on http://%s:%d/v1" % (args.host, args.port))
    print("  export OPENAI_BASE_URL=http://%s:%d/v1" % (args.host, args.port))
    print("  export OPENAI_API_KEY=samhati")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def cmd_fleet(args: argparse.Namespace) -> int:
    print(fleet.summary())
    return 0


def cmd_skills(args: argparse.Namespace) -> int:
    cfg = config_mod.load()
    lib = skills_mod.SkillLibrary(skills_mod.SkillLibrary.default_dirs(cfg.get("skills_dirs")))
    if args.action == "lock":
        path = skills_mod.lock(lib)
        print("%d skill(s) locked to %s" % (len(lib.skills), path))
        return 0
    if args.action == "verify":
        result = skills_mod.verify(lib)
        print(json.dumps(result, indent=2) if args.json else skills_mod.render_verify(result))
        return 0 if result.get("ok") else 1
    if args.action == "search" and args.name:
        cat = skills_mod.Catalogue()
        hits = cat.search(args.name, k=12)
        if not hits:
            print("nothing in the catalogue matches %r (%d indexed)" % (args.name, cat.count))
            return 1
        for h in hits:
            print("%-42s [%s]" % (h.get("id"), h.get("category")))
            print("    %s" % (h.get("description") or "")[:150])
        print("\n%d of %d skills match. Install with: samhati skills sync" % (len(hits), cat.count))
        return 0
    if args.action == "sync":
        return _skills_sync(args.source, cfg)
    if args.action == "show" and args.name:
        s = lib.load(args.name)
        if not s:
            print("no such skill: %s" % args.name, file=sys.stderr)
            return 1
        print("# %s\n\n%s" % (s.name, s.body))
        files = lib.files(args.name)
        if files:
            print("\nFiles: " + ", ".join(files))
        return 0
    if not lib.skills:
        cat = skills_mod.Catalogue()
        print("No skills installed. Samhati looks in: %s" % ", ".join(str(d) for d in lib.dirs))
        print("%d skills are indexed in the catalogue. `samhati skills sync` installs them all." % cat.count)
        return 0
    for s in lib.skills.values():
        print("%-28s %s" % (s.name, (s.description or "")[:90]))
    print("\n%d skills. `samhati skills show <name>` for the full text." % len(lib.skills))
    return 0


def _skills_sync(source: Optional[str], cfg: Dict[str, Any]) -> int:
    """Make all 1,600+ skills available without copying 96 MB into a config dir.

    Clones (or points at) the catalogue and adds its `skills/` folder to
    `skills_dirs`, so every skill is loadable by name and nothing is duplicated.
    """
    import subprocess
    target = Path.home() / ".samhati" / "skills-catalogue"
    src = source or "https://github.com/drsamonline/skills"
    if Path(src).expanduser().is_dir():
        root = Path(src).expanduser().resolve()
    else:
        if target.is_dir():
            root = target
            print("using existing checkout at %s" % root)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            print("cloning %s -> %s" % (src, target))
            proc = subprocess.run(["git", "clone", "--depth", "1", src, str(target)],
                                  capture_output=True, text=True)
            if proc.returncode != 0:
                print("clone failed: %s" % (proc.stderr or "").strip()[:400], file=sys.stderr)
                print("Pass a local path instead: samhati skills sync --source /path/to/skills")
                return 1
            root = target
    skills_dir = root / "skills" if (root / "skills").is_dir() else root
    count = len([d for d in skills_dir.iterdir() if (d / "SKILL.md").is_file()]) if skills_dir.is_dir() else 0
    dirs = list(cfg.get("skills_dirs") or [])
    if str(skills_dir) not in dirs:
        dirs.append(str(skills_dir))
        cfg["skills_dirs"] = dirs
        config_mod.save(cfg)
    print("\n%d skills available from %s" % (count, skills_dir))
    print("Config updated: %s" % (Path.home() / ".samhati" / config_mod.CONFIG_NAME))
    print("Try: samhati skills search pdf")
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    log = UndoLog.latest(Path.cwd() / ".samhati" / "undo")
    if not log or not log.entries:
        print("nothing to undo")
        return 0
    print("\n".join(log.undo(args.count)))
    return 0


def cmd_risk(args: argparse.Namespace) -> int:
    verdict = risk_mod.classify(args.command, cwd=Path.cwd())
    print(json.dumps(verdict, indent=2))
    return 0 if verdict["level"] in (risk_mod.SAFE, risk_mod.LOW) else 1


def cmd_verify(args: argparse.Namespace) -> int:
    ok, cmd, out = tools_mod.run_verification(Path.cwd(), args.command)
    print("%s  (%s)\n%s" % ("PASS" if ok else "FAIL", cmd or "no verifier found", out))
    return 0 if ok else 1


def cmd_diagnose(args: argparse.Namespace) -> int:
    from . import diagnostics, lang
    root = Path.cwd()
    if getattr(args, "fix", False):
        print("== repairing first")
        fixed = diagnostics.autofix(root, dry_run=False)
        if fixed["touched"]:
            print("  repaired %d file(s): %s" % (len(fixed["touched"]),
                                                 ", ".join(fixed["touched"][:6])))
        ran = [a["command"] for a in fixed["actions"] if a["step"] != "text"]
        print("  ran %d formatter/lint command(s)" % len(ran) if ran else "  no formatter installed")
        print()
    langs = lang.detect(root)
    kinds = [args.kind] if args.kind else ["test", "lint", "build"]
    result = diagnostics.check(root, kinds)
    diags = result["diagnostics"]
    if args.json:
        print(diagnostics.to_json(diags))
        return 0 if result["ok"] else 1
    print("languages: %s" % (", ".join(langs) or "none detected"))
    for c in result["checks"]:
        print("  ran  %-40s %-12s exit %s" % (c["command"][:40], c["lang"], c["code"]))
    print()
    print(diagnostics.compress(diags, limit=args.limit, context=2, root=root))
    return 0 if result["ok"] else 1


def cmd_fix(args: argparse.Namespace) -> int:
    from . import diagnostics
    root = Path.cwd()
    if not args.dry_run:
        dirty = _git_dirty(root)
        if dirty and not args.force:
            print("The working tree is dirty (%d changed file(s))." % dirty)
            print("Commit or stash first, or pass --force — formatters rewrite files in place "
                  "and git is the undo for those.")
            return 2
    result = diagnostics.autofix(root, dry_run=args.dry_run)
    verb = "would run" if args.dry_run else "ran"
    print("%s:" % verb)
    for act in result["actions"]:
        if act["step"] == "text":
            print("  text      %-40s %s" % (act["file"], ", ".join(act["rules"])))
        else:
            print("  %-9s %-40s%s" % (act["step"], act["command"][:40],
                                       "" if act.get("code", 0) == 0 else "  (exit %s)" % act.get("code")))
    if not result["actions"]:
        print("  nothing to do — no formatter installed and no safe repairs pending")
    if not args.dry_run:
        _print_git_stat(root)
        ok, cmd, out = tools_mod.run_verification(root)
        if cmd:
            print("\n%s  (%s)" % ("PASS" if ok else "FAIL", cmd))
            if not ok:
                from . import diagnostics as d
                print(d.compress(d.parse(out, root), limit=15, root=root))
            return 0 if ok else 1
    return 0


def _git_dirty(root: Path) -> int:
    import subprocess
    try:
        out = subprocess.run(["git", "status", "--porcelain"], cwd=str(root),
                             capture_output=True, text=True, timeout=10)
        return len([l for l in out.stdout.splitlines() if l.strip()])
    except Exception:
        return 0


def _print_git_stat(root: Path) -> None:
    import subprocess
    try:
        out = subprocess.run(["git", "diff", "--stat"], cwd=str(root),
                             capture_output=True, text=True, timeout=10)
        if out.stdout.strip():
            print("\ngit diff --stat:\n" + out.stdout.strip()[-2000:])
    except Exception:
        pass


def cmd_audit(args: argparse.Namespace) -> int:
    from . import audit as audit_mod
    root = Path.cwd()
    findings = audit_mod.scan(root, min_severity=args.min_severity)
    if not args.no_entropy:
        findings += audit_mod.high_entropy_strings(root)
    if args.json:
        print(audit_mod.to_json(findings))
    else:
        print(audit_mod.report(findings, limit=args.limit))
    if args.fail_on:
        return 1 if audit_mod.gate(findings, args.fail_on) else 0
    return 0


def cmd_perf(args: argparse.Namespace) -> int:
    from . import perf as perf_mod
    root = Path.cwd()
    if args.bench:
        result = perf_mod.bench(args.bench, root, runs=args.runs)
        print(perf_mod.format_bench(result))
        if args.save_baseline and result.get("ok"):
            path = perf_mod.save_baseline(result, root)
            print("baseline saved to %s" % path)
        return 0 if result.get("ok") else 1
    smells = perf_mod.scan(root, min_severity=args.min_severity)
    if args.json:
        print(perf_mod.to_json(smells))
    else:
        print(perf_mod.report(smells, limit=args.limit))
    return 0


def cmd_re(args: argparse.Namespace) -> int:
    from . import reverse as reverse_mod
    path = Path(args.path)
    if not path.is_file():
        print("no such file: %s" % args.path, file=sys.stderr)
        return 2
    report = reverse_mod.suspect(path, read_strings=not args.no_strings,
                                 run_tools=not args.no_tools)
    if args.json:
        print(reverse_mod.to_json(report))
        return 0
    print(reverse_mod.render_md(report))
    if args.save:
        paths = reverse_mod.save(report, Path.cwd() / ".samhati" / "re")
        print("\nsaved: %s\n       %s" % (paths["markdown"], paths["json"]))
    return 0


def cmd_tools(args: argparse.Namespace) -> int:
    from . import reverse as reverse_mod
    avail = reverse_mod.available_tools()
    found = {k: v for k, v in avail.items() if v}
    missing = [k for k, v in avail.items() if not v]
    print("available (%d):" % len(found))
    for k, v in sorted(found.items()):
        print("  %-14s %s" % (k, v))
    if missing:
        print("\nnot installed (%d): %s" % (len(missing), ", ".join(missing)))
    print("\nSamhati parses ELF, PE and Mach-O itself, so re_suspect works without any of these.")
    return 0


def cmd_clone(args: argparse.Namespace) -> int:
    from . import webclone
    try:
        cap = webclone.capture(args.url, inline=not args.no_inline, allow_local=args.allow_local,
                               respect_robots=not args.ignore_robots)
    except (RuntimeError, ValueError, PermissionError) as e:
        print(str(e), file=sys.stderr)
        return 1
    if cap.status >= 400:
        print("HTTP %s from %s" % (cap.status, args.url), file=sys.stderr)
        return 1
    out = Path(args.out)
    result = webclone.write_site(cap, out)
    print("captured %s (HTTP %s)" % (args.url, cap.status))
    print("  %-28s %d bytes, %d inlined assets" % (result["index"], len(cap.html), len(cap.assets)))
    print("  %-28s %d colours, %d font families" % (
        result["design"], result["tokens"]["counts"]["colors"],
        result["tokens"]["counts"]["font_families"]))
    print("  %s" % result["manifest"])
    if cap.errors:
        print("\n%d asset(s) could not be fetched:" % len(cap.errors))
        for e in cap.errors[:5]:
            print("  " + e)
    return 0


def cmd_fidelity(args: argparse.Namespace) -> int:
    from . import webclone
    against = Path(args.against)
    index = against / "index.html" if against.is_dir() else against
    if not index.is_file():
        print("no index.html at %s" % against, file=sys.stderr)
        return 2
    try:
        cap = webclone.capture(args.url, inline=False, allow_local=args.allow_local,
                               respect_robots=not args.ignore_robots)
    except (RuntimeError, ValueError, PermissionError) as e:
        print(str(e), file=sys.stderr)
        return 1
    css = index.parent / "styles.css"
    result = webclone.fidelity(cap, index.read_text(encoding="utf-8", errors="replace"),
                               css.read_text(encoding="utf-8", errors="replace") if css.is_file() else "")
    print(webclone.render_fidelity(result, args.url, str(index)))
    return 0 if result["verdict"] == "close" else 1


def _cost_line(summary: Dict[str, Any]) -> str:
    from . import cost as cost_mod
    usage = summary.get("tokens") or {}
    tokens = cost_mod.format_tokens(usage)
    money = ("~%s" % cost_mod.format_usd(summary.get("cost_usd"))
             if summary.get("cost_known") else "cost unknown")
    return "%s  %s" % (tokens, money)


def cmd_pixels(args: argparse.Namespace) -> int:
    from . import pixels as px
    if not args.against:
        info = px.available()
        if info["ok"]:
            print("pixel comparison is available")
            print("  browser: %s" % info["browser"])
            print("  Pillow:  yes")
        else:
            print(px.render({"ok": False, "error": "not available",
                             "missing": info["missing"]}))
        return 0 if info["ok"] else 1
    result = px.compare_targets(args.target, args.against, width=args.width,
                                height=args.height, tolerance=args.tolerance,
                                diff_out=Path(args.diff) if args.diff else None)
    print(px.to_json(result) if args.json else px.render(result))
    return 0 if result.get("ok") else 1


def cmd_sbom(args: argparse.Namespace) -> int:
    from . import sbom as sbom_mod
    import samhati
    payload = sbom_mod.to_json(Path.cwd(), name=Path.cwd().name, version=samhati.__version__)
    if args.out:
        Path(args.out).write_text(payload + "\n", encoding="utf-8")
        comps = sbom_mod.components(Path.cwd())
        print("%d component(s) written to %s" % (len(comps), args.out))
        return 0
    print(payload if args.json else sbom_mod.render(Path.cwd()))
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    from . import history as history_mod
    root = Path.cwd()
    hits = history_mod.scan(root, since=args.since, max_commits=args.max_commits)
    if args.acknowledge:
        path = history_mod.acknowledge(root, hits)
        print("%d finding(s) acknowledged in %s" % (len(hits), path))
        print("They will be reported as known from now on; new ones still shout.")
        return 0
    hits = history_mod.annotate(hits, root)
    print(history_mod.to_json(hits) if args.json else history_mod.report(hits))
    if args.fail_on:
        rank = {"low": 0, "medium": 1, "high": 2}
        # only what is new counts: an acknowledged finding is a decision, not a surprise
        fresh, _ = history_mod.split(hits)
        worst = max([rank.get(h.severity, 0) for h in fresh] or [0])
        return 1 if worst >= rank[args.fail_on] else 0
    return 0


def cmd_code(args: argparse.Namespace) -> int:
    from . import codemode
    source = Path(args.file).read_text(encoding="utf-8") if args.file else args.program
    if not source:
        print("usage: samhati code \"print(len(list_dir()))\"  (or --file prog.py)",
              file=sys.stderr)
        return 2
    # the same read-only surface the agent gets, built outside an agent run
    from . import gates, session as session_mod, skills as skills_mod, tools as tools_mod
    from .undo import UndoLog
    root = Path.cwd()
    sess = session_mod.Session(root=root / ".samhati", task="code mode")
    ctx = tools_mod.ToolContext(root=root, gate=gates.Gate({}, prompter=None),
                                undo=UndoLog(root / ".samhati"), session=sess,
                                index=None, skills=skills_mod.SkillLibrary([]))
    registry = tools_mod.Registry()
    ctx.registry = registry
    tools_map = tools_mod.code_mode_tools(
        ctx, ["read_file", "list_dir", "glob", "grep", "repo_map", "re_suspect"])
    result = codemode.run(source, tools_map)
    print(codemode.to_json(result) if args.json else codemode.render(result))
    return 0 if result.get("ok") else 1


def cmd_lsp(args: argparse.Namespace) -> int:
    from . import lsp as lsp_mod
    if not args.path:
        info = lsp_mod.available_for(Path.cwd())
        print("languages detected: %s" % (", ".join(info["languages"]) or "none"))
        if not info["servers"]:
            print("no language servers needed yet")
            return 0
        for lang_id, server in info["servers"].items():
            print("  %-12s %s" % (lang_id, server or "no server installed"))
        if not info["any"]:
            print("\nInstall one and Samhati uses it; nothing else changes.")
            print("  python:      pip install pyright   (or: pip install python-lsp-server)")
            print("  typescript:  npm i -g typescript-language-server typescript")
            print("  rust:        rustup component add rust-analyzer")
            print("  go:          go install golang.org/x/tools/gopls@latest")
        return 0
    result = lsp_mod.query(Path.cwd(), Path(args.path), args.action,
                           line=args.line, col=args.col, wait=args.wait)
    print(lsp_mod.to_json(result) if args.json else lsp_mod.render(result))
    return 0 if result.get("ok") else 1


def cmd_delegate(args: argparse.Namespace) -> int:
    from . import delegate as delegate_mod
    prompts = list(args.task or [])
    if args.file:
        try:
            prompts += [l.strip() for l in Path(args.file).read_text(encoding="utf-8").splitlines()
                        if l.strip() and not l.startswith("#")]
        except OSError as e:
            print(str(e), file=sys.stderr)
            return 2
    if not prompts:
        print("usage: samhati delegate \"task one\" \"task two\"  (or --file tasks.txt)",
              file=sys.stderr)
        return 2
    cfg = config_mod.load()
    report = delegate_mod.delegate(Path.cwd(), prompts, cfg=cfg,
                                   provider_id=args.provider, model=args.model,
                                   concurrency=args.jobs, max_steps=args.steps,
                                   clean=args.clean)
    print(delegate_mod.to_json(report) if args.json else delegate_mod.render(report))
    if args.diff:
        for task in report.get("tasks") or []:
            if task.get("patch"):
                print("\n=== %s ===\n%s" % (task["id"], task["patch"]))
    return 0 if report["summary"]["failed"] == 0 else 1


def cmd_plugins(args: argparse.Namespace) -> int:
    from . import plugins as plugins_mod
    cfg = config_mod.load()
    action = args.action or "list"
    if action == "new":
        if not args.name:
            print("usage: samhati plugins new <name>", file=sys.stderr)
            return 2
        try:
            path = plugins_mod.scaffold(args.name)
        except FileExistsError as e:
            print(str(e), file=sys.stderr)
            return 1
        print("created %s" % path)
        print("  plugin.py   the register(api) entry point")
        print("  plugin.json the manifest")
        print("\nEdit it, then: samhati plugins check %s" % args.name)
        return 0
    if action == "check":
        if not args.name:
            print("usage: samhati plugins check <name>", file=sys.stderr)
            return 2
        ok, rows = plugins_mod.check_lines(args.name)
        print("\n".join(rows))
        return 0 if ok else 1
    if action in ("enable", "disable"):
        if not args.name:
            print("usage: samhati plugins %s <name>" % action, file=sys.stderr)
            return 2
        try:
            path = plugins_mod.set_enabled(args.name, action == "enable", cfg)
        except KeyError as e:
            print(str(e), file=sys.stderr)
            return 1
        print("%sd %s (config: %s)" % (action, args.name, path))
        if action == "enable":
            ok, rows = plugins_mod.check_lines(args.name)
            print()
            print("\n".join(rows))
        return 0
    print("\n".join(plugins_mod.report_lines(cfg)))
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from . import evals
    if args.live:
        return _eval_live(args)
    results = evals.run(only=args.task or None, keep=args.keep)
    if args.json:
        print(evals.to_json(results))
    else:
        print(evals.render(results))
        diff = evals.compare(results)
        if diff:
            print("\n" + evals.render_compare(diff))
        if args.save_baseline:
            path = evals.save_baseline(results)
            print("\nbaseline saved to %s" % path)
    return 0 if all(r.passed for r in results) else 1


def _eval_live(args: argparse.Namespace) -> int:
    from . import eval_live
    cfg = config_mod.load()
    ready = eval_live.preflight(cfg, args.provider, args.model, args.max_cost,
                                args.allow_unpriced)
    if not ready["ok"]:
        print(eval_live.render({"ok": False, "error": ready["error"]}), file=sys.stderr)
        return 2
    runs = max(1, min(args.runs, eval_live.MAX_RUNS))
    if args.dry_run or not args.yes:
        print(eval_live.plan(args.task or None, runs, args.max_cost,
                             ready["model"], ready["provider"]))
        return 0
    report = eval_live.run(task_ids=args.task or None, runs=runs,
                           max_cost=args.max_cost, provider_id=args.provider,
                           model=args.model, cfg=cfg,
                           allow_unpriced=args.allow_unpriced)
    if not report.get("ok"):
        print(eval_live.render(report), file=sys.stderr)
        return 2
    print(eval_live.to_json(report) if args.json else eval_live.render(report))
    diff = eval_live.compare(report)
    if diff and not args.json:
        print("\n" + eval_live.render_compare(diff))
    if args.save_baseline:
        path = eval_live.save_baseline(report)
        if path:
            print("\nbaseline saved to %s" % path)
    return 0 if report["summary"]["rate"] >= 0 else 1


def cmd_sessions(args: argparse.Namespace) -> int:
    from . import cost as cost_mod
    states = session_mod.Session.list_states(Path.cwd(), limit=args.limit)
    if not states:
        print("no saved sessions in this project")
        return 0
    print("%-18s %-9s %-8s %-16s %s" % ("session", "status", "cost", "tokens", "task"))
    for st in states:
        usage = st.get("tokens") or {}
        money = ("~" + cost_mod.format_usd(st.get("cost_usd"))) if st.get("cost_known") else "?"
        tokens = "%s/%s" % (cost_mod.format_int(usage.get("prompt", 0)),
                            cost_mod.format_int(usage.get("completion", 0)))
        print("%-18s %-9s %-8s %-16s %s" % (
            st.get("session", "?")[:18], st.get("status", "?"), money, tokens,
            (st.get("task") or "")[:60]))
    print("\n%d session(s). `samhati resume` continues the most recent." % len(states))
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    from . import agent as agent_mod, gates as gates_mod
    state = (session_mod.Session.load_state(Path(args.id))
             if args.id and Path(args.id).is_file() else None)
    if state is None:
        states = session_mod.Session.list_states(Path.cwd(), limit=50)
        if args.id:
            states = [s for s in states if s.get("session") == args.id] or states[:1]
        state = states[0] if states else None
    if state is None:
        print("no saved session to resume", file=sys.stderr)
        return 2
    cfg = config_mod.load()
    if getattr(args, "context", None):
        cfg = dict(cfg)
        cfg["context_tokens"] = int(args.context)
    if args.yes:
        cfg = _auto_approve(cfg)
    interactive = not args.yes and gates_mod._tty()
    try:
        ag = agent_mod.build(cfg, root=Path.cwd(), provider_id=args.provider,
                             model=args.model, interactive=interactive,
                             on_event=None if args.json else _print_event)
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 2
    if not args.json:
        print("resuming %s  (%s, %s)" % (state.get("session"), state.get("status"),
                                         state.get("task", "")[:60]))
        print("carried forward: %s\n" % _cost_line(state))
    task = args.task or "Continue from where you stopped. Check the current state first, then finish the task."
    res = agent_mod.resume(ag, state, task)
    if args.json:
        print(json.dumps({"text": res["text"], "status": res["status"],
                          "session": res["session"]}, indent=2))
    else:
        s = res["session"]
        print("\n---")
        print("status=%s  steps=%s  writes=%s  verified=%s  %s" % (
            s["status"], s["steps"], s["writes"], s["verified"], _cost_line(s)))
    return 0 if res["status"] == "done" else 1


def cmd_support(args: argparse.Namespace) -> int:
    from . import support
    written = support.write(Path.cwd(), out=Path(args.out) if args.out else None,
                            as_zip=args.zip, include_transcript=args.transcript)
    print("support bundle written:")
    for label, path in written.items():
        print("  %-6s %s" % (label, path))
    print("\nIt contains no credentials: keys appear as set/unset, never as values.")
    print("Read it, then attach it to an issue: %s" % support.ISSUE_URL)
    return 0


def cmd_impact(args: argparse.Namespace) -> int:
    from . import impact as impact_mod
    print(impact_mod.plan(Path.cwd(), args.files, depth=args.depth))
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    path = Path.cwd() / ".samhati" / "runs.jsonl"
    if not path.is_file():
        print("no runs recorded in this project")
        return 0
    print(json.dumps(session_mod.summarise(path), indent=2))
    last = session_mod.Session.read_last(Path.cwd() / ".samhati")
    if last and not args.json:
        print("\nlast run: %s  status=%s  steps=%s  verified=%s" % (
            last.get("task", "")[:60], last.get("status"), last.get("steps"), last.get("verified")))
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    root = Path.cwd()
    written = []
    agents = root / "AGENTS.md"
    if not agents.exists() or args.force:
        agents.write_text(AGENTS_TEMPLATE, encoding="utf-8")
        written.append(str(agents))
    cfgp = root / config_mod.CONFIG_NAME
    if not cfgp.exists() or args.force:
        config_mod.save(config_mod.default_config(), cfgp)
        written.append(str(cfgp))
    skills_dir = root / ".samhati" / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    written.append(str(skills_dir) + "/")
    print("wrote:\n  " + "\n  ".join(written))
    print("\nNext: samhati doctor")
    return 0


AGENTS_TEMPLATE = """# AGENTS.md

Read by Samhati, Cline, Cursor, Claude Code, Codex and anything else that follows the
AGENTS.md convention. Keep it short and true.

## This project
- What it is: <one line>
- How to run it: <command>
- How to test it: <command>          # Samhati runs this to prove a change worked

## Rules
- Read a file before you edit it.
- Make the smallest change that solves the problem.
- Never claim a test passed without running it.
- Do not commit secrets. Refer to keys by environment variable name.
- Destructive actions (delete, force-push, migrations) need a human to say yes.
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="samhati", description=BANNER,
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog=__doc__)
    p.add_argument("--version", action="version", version="samhati " + __version__)
    sub = p.add_subparsers(dest="cmd")

    r = sub.add_parser("run", help="run one bounded task")
    r.add_argument("task")
    r.add_argument("--yes", "-y", action="store_true", help="auto-approve write and safe exec; destructive stays denied")
    r.add_argument("--steps", type=int, default=None)
    r.add_argument("--model", default=None)
    r.add_argument("--provider", default=None)
    r.add_argument("--no-verify", action="store_true")
    r.add_argument("--json", action="store_true")
    r.add_argument("--stream", dest="stream", action="store_true", default=None,
                   help="print tokens as they arrive (default: on when interactive)")
    r.add_argument("--no-stream", dest="stream", action="store_false")
    r.add_argument("--route", default=None,
                   help="comma-separated providers tried in order, e.g. sui,openai")
    r.add_argument("--context", type=int, default=None,
                   help="token budget for the whole transcript (free routes are often 8000)")
    r.add_argument("--continue", dest="resume", action="store_true",
                   help="resume the most recent session in this project")
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("chat", help="interactive session")
    c.add_argument("--model", default=None)
    c.add_argument("--provider", default=None)
    c.set_defaults(func=cmd_chat)

    doc = sub.add_parser("doctor", help="what is installed, what is missing, how to fix it")
    doc.add_argument("--fix", action="store_true", help="offer to run each install command")
    doc.add_argument("--yes", "-y", action="store_true", help="with --fix, do not ask")
    doc.add_argument("--json", action="store_true")
    doc.add_argument("--no-probe", action="store_true", help="skip the live provider round trip")
    doc.add_argument("--only-problems", action="store_true")
    doc.add_argument("--strict", action="store_true",
                     help="exit 1 if anything is missing (for a Dockerfile or CI gate)")
    doc.set_defaults(func=cmd_doctor)
    sub.add_parser("setup", help="write a config and pick a route").set_defaults(func=cmd_setup)
    pr = sub.add_parser("providers",
                        help="every known route: which are free, which have a key")
    pr.add_argument("--json", action="store_true")
    pr.set_defaults(func=cmd_providers)

    m = sub.add_parser("mcp", help="MCP server on stdio")
    m.set_defaults(func=cmd_mcp)

    s = sub.add_parser("serve", help="OpenAI-compatible endpoint")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8788)
    s.set_defaults(func=cmd_serve)

    sub.add_parser("fleet", help="git state and estate registry").set_defaults(func=cmd_fleet)

    k = sub.add_parser("skills", help="list, search, show or sync skills")
    k.add_argument("action", nargs="?", default="list",
                   choices=["list", "show", "search", "sync", "lock", "verify"])
    k.add_argument("name", nargs="?")
    k.add_argument("--source", default=None, help="path or URL for `skills sync`")
    k.add_argument("--json", action="store_true", help="for `skills verify`")
    k.set_defaults(func=cmd_skills)

    u = sub.add_parser("undo", help="reverse the last n mutations")
    u.add_argument("count", nargs="?", type=int, default=1)
    u.set_defaults(func=cmd_undo)

    k = sub.add_parser("risk", help="classify a shell command")
    k.add_argument("command")
    k.set_defaults(func=cmd_risk)

    v = sub.add_parser("verify", help="run this project's tests")
    v.add_argument("command", nargs="?")
    v.set_defaults(func=cmd_verify)

    dg = sub.add_parser("diagnose", help="run tests/lint/build and return structured errors")
    dg.add_argument("--kind", default=None, choices=["test", "lint", "build"])
    dg.add_argument("--limit", type=int, default=25)
    dg.add_argument("--json", action="store_true")
    dg.add_argument("--fix", action="store_true",
                    help="run formatters and safe repairs first, then diagnose again")
    dg.set_defaults(func=cmd_diagnose)

    fx = sub.add_parser("fix", help="apply formatters, safe repairs and lint --fix")
    fx.add_argument("--dry-run", action="store_true")
    fx.add_argument("--force", action="store_true", help="run even on a dirty working tree")
    fx.set_defaults(func=cmd_fix)

    au = sub.add_parser("audit", help="deterministic security scan")
    au.add_argument("--min-severity", default="low", choices=["low", "medium", "high"])
    au.add_argument("--fail-on", default=None, choices=["low", "medium", "high"])
    au.add_argument("--no-entropy", action="store_true")
    au.add_argument("--limit", type=int, default=40)
    au.add_argument("--json", action="store_true")
    au.set_defaults(func=cmd_audit)

    pf = sub.add_parser("perf", help="performance smells, and a benchmark harness")
    pf.add_argument("--bench", default=None, help="command to time, e.g. 'pytest -q'")
    pf.add_argument("--runs", type=int, default=3)
    pf.add_argument("--save-baseline", action="store_true")
    pf.add_argument("--limit", type=int, default=30)
    pf.add_argument("--min-severity", default="low", choices=["low", "medium", "high"])
    pf.add_argument("--json", action="store_true")
    pf.set_defaults(func=cmd_perf)

    re_p = sub.add_parser("re", help="reverse-engineer a binary: identity, protections, imports")
    re_p.add_argument("path")
    re_p.add_argument("--json", action="store_true")
    re_p.add_argument("--save", action="store_true", help="write markdown + json into .samhati/re/")
    re_p.add_argument("--no-strings", action="store_true")
    re_p.add_argument("--no-tools", action="store_true", help="pure-Python parsing only")
    re_p.set_defaults(func=cmd_re)

    sub.add_parser("tools", help="which reverse-engineering tools are installed").set_defaults(func=cmd_tools)

    cl = sub.add_parser("clone", help="capture a page and extract its design tokens")
    cl.add_argument("url")
    cl.add_argument("--out", default="captured")
    cl.add_argument("--no-inline", action="store_true")
    cl.add_argument("--allow-local", action="store_true")
    cl.add_argument("--ignore-robots", action="store_true",
                    help="skip the robots.txt check (only if you have the right to)")
    cl.set_defaults(func=cmd_clone)

    fi = sub.add_parser("fidelity", help="score a rebuild against the live original")
    fi.add_argument("url")
    fi.add_argument("--against", required=True, help="directory containing index.html")
    fi.add_argument("--allow-local", action="store_true")
    fi.add_argument("--ignore-robots", action="store_true")
    fi.set_defaults(func=cmd_fidelity)

    px = sub.add_parser("pixels", help="render two pages and count the pixels that differ")
    px.add_argument("target")
    px.add_argument("--against", default=None, help="the other page or file to compare")
    px.add_argument("--width", type=int, default=1280)
    px.add_argument("--height", type=int, default=800)
    px.add_argument("--tolerance", type=int, default=16, help="0-255 per channel")
    px.add_argument("--diff", default=None, help="write a diff image here")
    px.add_argument("--json", action="store_true")
    px.set_defaults(func=cmd_pixels)

    sb = sub.add_parser("sbom", help="components from the dependency manifests")
    sb.add_argument("--json", action="store_true", help="CycloneDX 1.5 JSON")
    sb.add_argument("--out", default=None, help="write the CycloneDX JSON here")
    sb.set_defaults(func=cmd_sbom)

    hi = sub.add_parser("history", help="secrets in git history, not just the working tree")
    hi.add_argument("--since", default=None)
    hi.add_argument("--max-commits", type=int, default=2000)
    hi.add_argument("--fail-on", default=None, choices=["low", "medium", "high"],
                    help="exit 1 on a new finding at or above this severity")
    hi.add_argument("--acknowledge", action="store_true",
                    help="record the current findings as deliberate")
    hi.add_argument("--json", action="store_true")
    hi.set_defaults(func=cmd_history)

    cm = sub.add_parser("code", help="run one small program that calls the read-only tools")
    cm.add_argument("program", nargs="?", default=None)
    cm.add_argument("--file", default=None)
    cm.add_argument("--json", action="store_true")
    cm.set_defaults(func=cmd_code)

    ls = sub.add_parser("lsp", help="definitions, references and diagnostics from a language server")
    ls.add_argument("path", nargs="?", default=None)
    ls.add_argument("--action", default="diagnostics",
                    choices=["definition", "references", "diagnostics"])
    ls.add_argument("--line", type=int, default=1)
    ls.add_argument("--col", type=int, default=1)
    ls.add_argument("--wait", type=float, default=10.0,
                    help="seconds to wait for the server's diagnostics")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_lsp)

    dl = sub.add_parser("delegate", help="run several tasks in parallel, each in its own tree")
    dl.add_argument("task", nargs="*")
    dl.add_argument("--file", default=None, help="one prompt per line")
    dl.add_argument("--jobs", "-j", type=int, default=3)
    dl.add_argument("--steps", type=int, default=None)
    dl.add_argument("--model", default=None)
    dl.add_argument("--provider", default=None)
    dl.add_argument("--diff", action="store_true", help="print each task's patch")
    dl.add_argument("--clean", action="store_true", help="remove the trees afterwards")
    dl.add_argument("--json", action="store_true")
    dl.set_defaults(func=cmd_delegate)

    pl = sub.add_parser("plugins", help="list, inspect, enable or scaffold plugins")
    pl.add_argument("action", nargs="?", default="list",
                    choices=["list", "check", "enable", "disable", "new"])
    pl.add_argument("name", nargs="?")
    pl.set_defaults(func=cmd_plugins)

    ev = sub.add_parser("eval", help="run the deterministic eval suite")
    ev.add_argument("--task", action="append", default=None, help="one task id, repeatable")
    ev.add_argument("--json", action="store_true")
    ev.add_argument("--keep", action="store_true", help="keep the fixture directories")
    ev.add_argument("--yes", "-y", action="store_true", help="actually spend the money")
    ev.add_argument("--save-baseline", action="store_true")
    ev.add_argument("--live", action="store_true",
                    help="run the same tasks against a real model (spends money)")
    ev.add_argument("--runs", type=int, default=3, help="runs per task, 1-10")
    ev.add_argument("--max-cost", type=float, default=None,
                    help="hard cap in USD, checked after every task (required with --live)")
    ev.add_argument("--allow-unpriced", action="store_true",
                    help="accept an unenforceable cap for a model with no list price")
    ev.add_argument("--dry-run", action="store_true", help="print the plan and stop")
    ev.add_argument("--provider", default=None)
    ev.add_argument("--model", default=None)
    ev.set_defaults(func=cmd_eval)

    se = sub.add_parser("sessions", help="saved sessions in this project, with their cost")
    se.add_argument("--limit", type=int, default=20)
    se.set_defaults(func=cmd_sessions)

    rs = sub.add_parser("resume", help="continue a saved session")
    rs.add_argument("id", nargs="?", default=None)
    rs.add_argument("--task", default=None)
    rs.add_argument("--model", default=None)
    rs.add_argument("--provider", default=None)
    rs.add_argument("--yes", "-y", action="store_true")
    rs.add_argument("--json", action="store_true")
    rs.set_defaults(func=cmd_resume)

    sb = sub.add_parser("support", help="one redacted file that answers \"what is your setup?\"")
    sb.add_argument("--out", default=None)
    sb.add_argument("--zip", action="store_true", help="also write a zip with the raw json")
    sb.add_argument("--transcript", action="store_true", help="include the last run's events")
    sb.set_defaults(func=cmd_support)

    im = sub.add_parser("impact", help="what depends on these files, and which tests catch it")
    im.add_argument("files", nargs="+")
    im.add_argument("--depth", type=int, default=5)
    im.set_defaults(func=cmd_impact)

    ru = sub.add_parser("runs", help="summarise the evidence log")
    ru.add_argument("--json", action="store_true")
    ru.set_defaults(func=cmd_runs)

    i = sub.add_parser("init", help="drop AGENTS.md, config and skills dir here")
    i.add_argument("--force", action="store_true")
    i.set_defaults(func=cmd_init)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    debug = "--debug" in argv
    argv = [a for a in argv if a != "--debug"]
    parser = build_parser()
    args = parser.parse_args(argv)
    args.debug = debug
    if not getattr(args, "func", None):
        # No subcommand: set up if there is no route, otherwise chat.
        cfg = config_mod.load()
        if config_mod.resolve(cfg, config_mod.provider_specs(cfg)) is None:
            return cmd_setup(args)
        return cmd_chat(args)
    from . import problems
    code = 0
    try:
        code = int(args.func(args))
    except KeyboardInterrupt:
        print()
        return 130
    except BrokenPipeError:
        return 0
    except Exception as exc:                      # noqa: BLE001 — reported, never swallowed
        where = ""
        if args.debug:
            import traceback
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            where = "%s:%d" % (frame.filename, frame.lineno)
        print(problems.error_block(exc, debug=args.debug, where=where), file=sys.stderr)
        return 70
    finally:
        summary = problems.render()
        if summary:
            print("\n" + summary, file=sys.stderr)
            saved = problems.persist(Path.cwd())
            if saved:
                print("(recorded in %s — `samhati support` bundles it)" % saved, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
