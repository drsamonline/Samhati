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
    if kind == "text" and kw.get("text"):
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
    cfg = config_mod.load()
    specs = config_mod.provider_specs(cfg)
    print(BANNER)
    print("Python %s on %s" % (sys.version.split()[0], sys.platform))
    print("Config: %s" % ", ".join(str(p) for p in config_mod.config_paths() if p.is_file()) or "(none — defaults)")
    print("Project: %s" % Path.cwd())
    print("Skills: %d installed from %d dirs" % (
        len(skills_mod.SkillLibrary(skills_mod.SkillLibrary.default_dirs(cfg.get("skills_dirs"))).skills),
        len(skills_mod.SkillLibrary.default_dirs(cfg.get("skills_dirs")))))
    print("\nRoutes (a route is live only if it answered):\n")
    live = 0
    for spec in specs:
        if not spec.get("api_key") and spec["id"] not in ("ollama", "llamacpp", "sui"):
            continue
        prov = providers.build(spec, timeout=15)
        r = prov.probe()
        if r["ok"]:
            live += 1
        print("  %-4s %-12s %-40s %s" % ("LIVE" if r["ok"] else "off", spec["id"],
                                         (spec.get("base_url") or "")[:40],
                                         (r.get("text") or r.get("error") or "")[:40]))
    chosen = config_mod.resolve(cfg, specs)
    print("\nWould use: %s" % (("%s / %s" % (chosen["id"], chosen.get("model"))) if chosen else "nothing — set a key"))
    print("Verifier: %s" % (tools_mod.run_verification(Path.cwd())[1] or "none found in this project"))
    print("Live routes: %d" % live)
    return 0 if live else 1


def cmd_run(args: argparse.Namespace) -> int:
    from . import agent as agent_mod
    cfg = config_mod.load()
    if args.yes:
        cfg = _auto_approve(cfg)
    interactive = not args.yes and gates._tty()
    try:
        ag = agent_mod.build(cfg, root=Path.cwd(), provider_id=args.provider, model=args.model,
                             interactive=interactive,
                             on_event=None if args.json else _print_event)
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 2
    if not args.json:
        print(BANNER, end="")
        print("provider=%s model=%s\n" % (ag.provider.id, ag.provider.model))
    res = ag.run(args.task, max_steps=args.steps, verify=not args.no_verify)
    if args.json:
        print(json.dumps({"text": res["text"], "status": res["status"],
                          "session": res["session"]}, indent=2))
    else:
        print("\n---")
        s = res["session"]
        print("status=%s  steps=%s  tool_calls=%s  writes=%s  verified=%s  %ss" % (
            s["status"], s["steps"], s["tool_calls"], s["writes"], s["verified"], s["seconds"]))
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
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("chat", help="interactive session")
    c.add_argument("--model", default=None)
    c.add_argument("--provider", default=None)
    c.set_defaults(func=cmd_chat)

    sub.add_parser("doctor", help="probe every route").set_defaults(func=cmd_doctor)
    sub.add_parser("setup", help="write a config and pick a route").set_defaults(func=cmd_setup)

    m = sub.add_parser("mcp", help="MCP server on stdio")
    m.set_defaults(func=cmd_mcp)

    s = sub.add_parser("serve", help="OpenAI-compatible endpoint")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8788)
    s.set_defaults(func=cmd_serve)

    sub.add_parser("fleet", help="git state and estate registry").set_defaults(func=cmd_fleet)

    k = sub.add_parser("skills", help="list, search, show or sync skills")
    k.add_argument("action", nargs="?", default="list",
                   choices=["list", "show", "search", "sync"])
    k.add_argument("name", nargs="?")
    k.add_argument("--source", default=None, help="path or URL for `skills sync`")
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

    ru = sub.add_parser("runs", help="summarise the evidence log")
    ru.add_argument("--json", action="store_true")
    ru.set_defaults(func=cmd_runs)

    i = sub.add_parser("init", help="drop AGENTS.md, config and skills dir here")
    i.add_argument("--force", action="store_true")
    i.set_defaults(func=cmd_init)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        # No subcommand: set up if there is no route, otherwise chat.
        cfg = config_mod.load()
        if config_mod.resolve(cfg, config_mod.provider_specs(cfg)) is None:
            return cmd_setup(args)
        return cmd_chat(args)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print()
        return 130
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
