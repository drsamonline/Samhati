"""The loop.

observe → retrieve → propose → gate → apply → verify → log, bounded at every
step. The model proposes; the gate decides; the verifier is the only thing
allowed to say a change worked.

The rules in the system prompt are not decoration: each one is enforced
somewhere in code, and the tests in tests/ point at where.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import config as config_mod
from . import context, gates, session as session_mod, skills as skills_mod, tools as tools_mod
from .undo import UndoLog

SYSTEM = """You are Samhati, a coding agent running on the user's machine.

You are not a chat assistant. You change code, and you prove the change worked.

## How you work
1. Orient before you act: `repo_map`, `search_code`, `list_dir`, `grep`. Read a file before you edit it.
2. Before editing a file, run `impact` on it. It names the tests that can catch a break — run those, not the one nearby.
3. Plan with `todo` when the task has more than two steps.
4. Make the smallest change that solves the problem. Prefer `edit_file` over rewriting a whole file.
5. After changing code, run `verify`. A change you have not verified is not done.
6. When something fails, run `diagnose` instead of piping raw compiler output. It returns the
   distinct errors, deduplicated and quoted with the source line. Never paste a log at yourself.
7. Before you call security or performance done, run `security_scan` and `perf_scan`. They are
   deterministic and free; your opinion of your own code is not evidence.
8. Working on a binary? `re_suspect` reports what the file declares — format, protections,
   imports, fingerprints — with the source of every claim. Say what it proves, not what you
   suspect. Analysis only: never claim a binary is safe, and never unpack or defeat protection.
9. For "where is this defined" or "what uses this", use `lsp`. A language server answers
   with the compiler's opinion; `search_code` only guesses. If no server is installed the
   tool says so — say that to the user rather than guessing.
10. Rebuilding a UI? `clone_site` captures the original and writes DESIGN.md; `fidelity` scores
   your rebuild against it. Report the score and the weakest signal, not "looks the same".
11. If something fails because a tool is not installed, run `check_environment` and tell the
    user the exact install command. Never describe a skipped check as a pass.
12. If a tool returns DENIED, that is the user's decision. Say what you would have run and stop
   that path. Never try to route around a denial.
13. Never invent file contents, APIs, test results or error messages. If you do not know, read the file
   or say you do not know.

## Hard limits
- You cannot read or write outside the project root.
- `destructive` actions (delete, force-push, migrations) need explicit human confirmation and are
  denied by default. If one is denied, propose an alternative instead of retrying.
- Never put a secret in a file, a command, or a log. Refer to keys by environment variable name.
- Never claim a test passed unless `verify` returned PASS in this session.

## Style
Match the surrounding code. No unrelated refactors. No comments that restate the code.
"""


class Agent:
    def __init__(self, provider, root: Optional[Path] = None, cfg: Optional[Dict[str, Any]] = None,
                 gate: Optional[gates.Gate] = None, session: Optional[session_mod.Session] = None,
                 skills: Optional[skills_mod.SkillLibrary] = None,
                 registry: Optional[tools_mod.Registry] = None,
                 on_event=None, include_web: bool = True, stream: bool = False):
        self.cfg = cfg or config_mod.default_config()
        self.provider = provider
        self.root = Path(root or Path.cwd()).resolve()
        self.session = session or session_mod.Session(
            root=self.root / ".samhati",
            provider=getattr(provider, "id", "?"),
            model=getattr(provider, "model", "?"),
        )
        self.gate = gate or gates.Gate(self.cfg.get("permissions"))
        self.undo = UndoLog(self.root / ".samhati" / "undo", self.session.id)
        self.skills = skills or skills_mod.SkillLibrary(
            skills_mod.SkillLibrary.default_dirs(self.cfg.get("skills_dirs")))
        self.index = context.RepoIndex(self.root)
        self.registry = registry or tools_mod.Registry(tools_mod.default_tools(include_web))
        self.catalogue = skills_mod.Catalogue()
        self.plugins: List[dict] = []
        if (self.cfg.get("plugins") or {}).get("enabled"):
            from . import plugins as plugins_mod
            self.plugins = plugins_mod.load(self.cfg, self.registry)
        self.ctx = tools_mod.ToolContext(
            root=self.root, gate=self.gate, undo=self.undo, session=self.session,
            index=self.index, skills=self.skills, catalogue=self.catalogue)
        self.ctx.registry = self.registry
        self.on_event = on_event
        self.stream = stream
        self.messages: List[Dict[str, Any]] = []
        self._system: str = ""
        self._repeat: Dict[str, int] = {}

    # -- prompt ----------------------------------------------------------
    def budget(self) -> int:
        """Tokens the whole transcript may use. Free routes are often 8k, not 200k."""
        try:
            return int(self.cfg.get("context_tokens") or 60000)
        except (TypeError, ValueError):
            return 60000

    def system_prompt(self, tight: bool = False) -> str:
        """`tight` drops the optional sections. A small window cannot afford the outline
        and the skill index, and a prompt that overflows is worse than a shorter one."""
        parts = [SYSTEM]
        parts.append("\n## Where you are\nProject root: %s\nTool tiers: %s" % (
            self.root,
            ", ".join("%s=%s" % (k, v) for k, v in sorted(self.gate.permissions.items())),
        ))
        try:
            self.index.build()
            if not tight:
                outline = self.index.outline(limit_files=30)
                if outline:
                    parts.append("\n## Outline (symbols per file)\n" + outline)
            parts.append("\n%d files indexed." % len(self.index.files))
        except Exception:
            pass
        skill_index = "" if tight else self.skills.index()
        if skill_index:
            parts.append("\n## Skills available (load one with load_skill when it fits)\n" + skill_index)
        if self.catalogue.rows:
            parts.append("\n## Skill catalogue\n%d skills are indexed. Use search_skills(\"what you need\") "
                         "to find the right one, then load_skill(name) to read it."
                         % self.catalogue.count)
        return "\n".join(parts)

    def _ensure_system_prompt(self) -> None:
        """Build the system message, tightening it if the window is small.

        A free route is often 8k tokens. The full prompt — outline, skill index, tool
        descriptions — can be most of that, and a prompt that overflows is worse than a
        shorter one.
        """
        budget = self.budget()
        if not self._system:
            tight = budget < 16000
            self._system = self.system_prompt(tight=tight)
            if context.estimate_tokens(self._system) > budget * 0.5:
                self._system = self.system_prompt(tight=True)
                self._emit("note", text="tight system prompt: the window is %d tokens"
                                        % budget)
            self.messages.insert(0, {"role": "system", "content": self._system})
            return
        if self.messages and self.messages[0].get("role") == "system":
            self.messages[0]["content"] = self._system

    def _already_called(self, name: str, arguments: str) -> Optional[int]:
        """How many times this exact call has been made. Free quota is not infinite."""
        key = "%s\x00%s" % (name, arguments)
        self._repeat[key] = self._repeat.get(key, 0) + 1
        return self._repeat[key]

    def _emit(self, kind: str, **kw) -> None:
        if self.on_event:
            try:
                self.on_event(kind, kw)
            except Exception:
                pass

    # -- the loop --------------------------------------------------------
    def run(self, task: str, max_steps: Optional[int] = None, verify: Optional[bool] = None,
            history: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        budget = int(max_steps or self.cfg.get("max_steps") or 40)
        want_verify = self.cfg.get("verify", True) if verify is None else verify
        self.session.task = task
        self.messages = history or [{"role": "system", "content": self.system_prompt()}]
        if not history:
            self.messages.append({"role": "user", "content": task})
        else:
            self.messages.append({"role": "user", "content": task})

        final_text = ""
        for step in range(budget):
            self.session.steps = step + 1
            self._ensure_system_prompt()
            compacted, saved = context.compact(self.messages, self.budget())
            if saved:
                self.messages = compacted
                self.session.event("compact", saved_tokens=saved)
            try:
                resp = self._ask()
            except Exception as e:
                self.session.event("provider_error", error=str(e))
                return {"text": "Provider error: %s" % e, "status": "blocked",
                        "session": self.session.summary(), "messages": self.messages}

            self.session.add_usage(resp.get("usage"))
            calls = resp.get("tool_calls") or []
            text = resp.get("text") or ""
            # A streamed turn already printed its text as it arrived.
            if text and not getattr(self, "_streamed_text", False):
                self._emit("text", text=text)
            self._streamed_text = False
            self.session.event("step", n=step + 1, tool_calls=len(calls), text=text[:400])

            if not calls:
                final_text = text
                break

            self.messages.append({"role": "assistant", "content": text, "tool_calls": calls})
            for call in calls:
                name = call.get("name") or ""
                raw = call.get("arguments") or "{}"
                try:
                    args = json.loads(raw) if isinstance(raw, str) else dict(raw)
                except ValueError:
                    out = "ERROR: arguments were not valid JSON: %s" % str(raw)[:300]
                    self._emit("tool", name=name, args={}, result=out)
                    self.messages.append({"role": "tool", "tool_call_id": call.get("id"),
                                          "name": name, "content": out})
                    continue
                # The same call with the same arguments twice is a loop, not progress.
                # On a free tier it is also someone's quota.
                seen = self._already_called(name, raw if isinstance(raw, str) else str(raw))
                if seen >= 3:
                    result = ("STOPPED: you have already called %s with these exact "
                              "arguments %d times. The answer is above. Do something "
                              "different, or finish." % (name, seen - 1))
                    self._emit("tool", name=name, args=args, result=result)
                    self.messages.append({"role": "tool", "tool_call_id": call.get("id"),
                                          "name": name, "content": result})
                    continue
                self._emit("tool", name=name, args=args, result=None)
                result = self.registry.execute(name, args, self.ctx)
                self._emit("result", name=name, result=result)
                self.session.event("tool", name=name, args=args, result=str(result)[:600])
                self.messages.append({"role": "tool", "tool_call_id": call.get("id"),
                                      "name": name, "content": str(result)[:tools_mod.MAX_OUTPUT]})
        else:
            final_text = final_text or "(step budget of %d exhausted)" % budget

        # The verification gate. Nothing is "done" without it.
        if want_verify and self.session.writes and self.session.verified is None:
            ok, cmd, out = tools_mod.run_verification(self.root)
            self.session.verified = ok if cmd else None
            self.session.verify_output = out
            self.session.event("verify", command=cmd, ok=ok)
            if cmd and not ok:
                self._emit("verify", ok=False, command=cmd, output=out)
                final_text = self._repair(final_text, cmd, out, budget)

        self.session.turns.append({"task": task, "status": self.session.status,
                                   "steps": self.session.steps,
                                   "tokens": dict(self.session.usage)})
        self.session.save()
        self.session.save_state(self.messages)
        return {"text": final_text, "status": self.session.status,
                "session": self.session.summary(), "messages": self.messages,
                "verify_output": self.session.verify_output}

    def _ask(self) -> Dict[str, Any]:
        """One model turn. Streams when the route can and the caller wants it, and
        returns exactly the same shape either way — the loop must not care."""
        tools = self.registry.schemas()
        if not (self.stream and getattr(self.provider, "supports_stream", False)):
            return self.provider.chat(self.messages, tools=tools)
        result: Optional[Dict[str, Any]] = None
        self._streamed_text = False
        for event in self.provider.stream(self.messages, tools=tools):
            if event.get("type") == "text":
                self._streamed_text = True
                self._emit("delta", text=event["text"])
            elif event.get("type") == "done":
                result = event["result"]
        if result is None:
            # A stream that ended without a done event is a provider bug, not a
            # silent success: fall back to one blocking call rather than lose the turn.
            self.session.event("stream_incomplete")
            return self.provider.chat(self.messages, tools=tools)
        self._emit("delta_end")
        return result

    def _repair(self, final_text: str, cmd: str, out: str, budget: int) -> str:
        """One bounded repair turn, then stop. Never an unbounded retry loop."""
        self.messages.append({
            "role": "user",
            "content": ("The project's tests failed after your change. This is real output, not a guess:\n\n"
                        "$ %s\n%s\n\nFix the cause, then run verify again. If you cannot fix it, say so "
                        "and describe what you changed." % (cmd, out[-4000:])),
        })
        try:
            resp = self.provider.chat(self.messages, tools=self.registry.schemas())
        except Exception as e:
            return final_text + "\n\n[repair turn failed: %s]" % e
        calls = resp.get("tool_calls") or []
        if not calls:
            return (resp.get("text") or final_text) + "\n\n[unverified: %s still failing]" % cmd
        self.messages.append({"role": "assistant", "content": resp.get("text") or "", "tool_calls": calls})
        for call in calls:
            try:
                args = json.loads(call.get("arguments") or "{}")
            except ValueError:
                args = {}
            result = self.registry.execute(call.get("name") or "", args, self.ctx)
            self.messages.append({"role": "tool", "tool_call_id": call.get("id"),
                                  "name": call.get("name"), "content": str(result)[:tools_mod.MAX_OUTPUT]})
        ok, cmd2, out2 = tools_mod.run_verification(self.root)
        self.session.verified = ok
        self.session.verify_output = out2
        self.session.event("verify_retry", command=cmd2, ok=ok)
        tail = "\n\n[%s after repair: %s]" % ("verified" if ok else "still failing", cmd2)
        return (resp.get("text") or final_text) + tail


def resume(agent: "Agent", state: Dict[str, Any], task: str) -> Dict[str, Any]:
    """Continue a saved session: keep its history, its totals, and its identity."""
    history = state.get("messages") or []
    # A fresh system prompt: the repository may have changed since the run stopped.
    if history and history[0].get("role") == "system":
        history = [{"role": "system", "content": agent.system_prompt()}] + history[1:]
    agent.session.id = state.get("session") or agent.session.id
    agent.session.task = state.get("task") or ""
    agent.session.usage = state.get("tokens") or agent.session.usage
    agent.session.cost_usd = state.get("cost_usd")
    agent.session.cost_known = bool(state.get("cost_known"))
    agent.session.turns = state.get("turns") or []
    return agent.run(task, history=history or None)


def build(cfg: Optional[Dict[str, Any]] = None, root: Optional[Path] = None,
          provider_id: Optional[str] = None, model: Optional[str] = None,
          interactive: bool = False, on_event=None, provider=None) -> Agent:
    """Assemble an agent from config, environment and the filesystem. No key required
    to construct one; a key is required to run it against a real provider."""
    cfg = cfg or config_mod.load()
    specs = config_mod.provider_specs(cfg)
    if provider_id:
        cfg = dict(cfg)
        cfg["provider"] = provider_id
    spec = config_mod.resolve(cfg, specs)
    if spec is None and provider is None:
        raise RuntimeError(
            "No provider found. Samhati looked for a running sui gateway, a local Ollama, and these "
            "environment variables: %s. Set one, or run `samhati setup`."
            % ", ".join(sorted({s["key_env"] for s in config_mod.KEY_PROVIDERS if s.get("key_env")})))
    from . import providers
    if provider is not None:
        prov = provider                      # a chain, or anything else already built
    else:
        prov = providers.build(spec, model if model and model != "auto" else cfg.get("model")
                               if cfg.get("model") not in (None, "auto") else None)
    gate = gates.Gate(cfg.get("permissions"),
                      prompter=gates.cli_prompter if interactive else None,
                      deny_paths=cfg.get("deny_paths"))
    return Agent(prov, root=root, cfg=cfg, gate=gate, on_event=on_event)
