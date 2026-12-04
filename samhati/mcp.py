"""Samhati as an MCP server, so other coding agents can call it.

Newline-delimited JSON-RPC 2.0 over stdio, no SDK, no dependencies. Exposes the
whole tool surface plus four high-level tools, and every installed skill as both
a prompt and a resource — which is how Cline, Cursor, Claude Code, Continue,
Zed, or anything else that speaks MCP gets Samhati's gates and verifier for free.

    samhati mcp

Then in the host's MCP config:

    {"mcpServers": {"samhati": {"command": "samhati", "args": ["mcp"]}}}
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__, config as config_mod, fleet, gates, session as session_mod
from . import skills as skills_mod, tools as tools_mod
from .undo import UndoLog

PROTOCOL = "2025-06-18"
SUPPORTED = ["2024-11-05", "2025-03-26", "2025-06-18"]


class McpServer:
    def __init__(self, root: Optional[Path] = None, cfg: Optional[Dict[str, Any]] = None,
                 out=None, registry: Optional[tools_mod.Registry] = None):
        self.root = Path(root or Path.cwd()).resolve()
        self.cfg = cfg or config_mod.load()
        self.out = out or sys.stdout
        perms = dict(self.cfg.get("permissions") or {})
        # Over MCP the *host* is the human's proxy, but a host is not a human:
        # exec stays denied until it is granted in config or by environment.
        if perms.get("exec") == "ask":
            perms["exec"] = "allow" if __import__("os").environ.get("SAMHATI_MCP_ALLOW_EXEC") == "1" else "deny"
        self.session = session_mod.Session(root=self.root / ".samhati", task="mcp")
        self.gate = gates.Gate(perms, prompter=None, deny_paths=self.cfg.get("deny_paths"))
        self.undo = UndoLog(self.root / ".samhati" / "undo", self.session.id)
        self.skills = skills_mod.SkillLibrary(
            skills_mod.SkillLibrary.default_dirs(self.cfg.get("skills_dirs")))
        from . import context
        self.index = context.RepoIndex(self.root)
        self.registry = registry or tools_mod.Registry(tools_mod.default_tools(True))
        self.ctx = tools_mod.ToolContext(root=self.root, gate=self.gate, undo=self.undo,
                                         session=self.session, index=self.index, skills=self.skills,
                                         catalogue=skills_mod.Catalogue())

    # -- transport -------------------------------------------------------
    def _send(self, msg: Dict[str, Any]) -> None:
        self.out.write(json.dumps(msg) + "\n")
        self.out.flush()

    def _error(self, mid, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}})

    def _result(self, mid, result: Dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "id": mid, "result": result})

    # -- tools -----------------------------------------------------------
    def tool_list(self) -> List[Dict[str, Any]]:
        tools = [{"name": t.name, "description": t.description, "inputSchema": t.parameters}
                 for t in self.registry.tools.values()]
        tools += [
            {"name": "samhati_ask",
             "description": "Run Samhati's full coding loop on a task in this project. It plans, edits, "
                            "gates and verifies, and returns what it proved.",
             "inputSchema": {"type": "object",
                             "properties": {"task": {"type": "string"},
                                            "max_steps": {"type": "integer"},
                                            "verify": {"type": "boolean"}},
                             "required": ["task"]}},
            {"name": "samhati_verify",
             "description": "Run this project's own tests and report PASS/FAIL with the real output.",
             "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}}}},
            {"name": "samhati_risk",
             "description": "Classify a shell command by blast radius before running it: "
                            "safe | low | confirm | catastrophic.",
             "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}},
                             "required": ["command"]}},
            {"name": "samhati_fleet",
             "description": "Report the project's git state and the estate registry, if one is present.",
             "inputSchema": {"type": "object", "properties": {}}},
            {"name": "samhati_undo",
             "description": "Reverse the last N file mutations made by this server session.",
             "inputSchema": {"type": "object", "properties": {"count": {"type": "integer"}}}},
        ]
        return tools

    def call(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        from . import risk as risk_mod
        try:
            if name == "samhati_ask":
                return self._ask(args)
            if name == "samhati_verify":
                ok, cmd, out = tools_mod.run_verification(self.root, args.get("command"))
                return _text(("%s  (%s)\n%s" % ("PASS" if ok else "FAIL", cmd or "no verifier", out))[:20000],
                             not ok)
            if name == "samhati_risk":
                v = risk_mod.classify(args.get("command", ""), cwd=self.root,
                                      deny_paths=self.gate.deny_paths)
                return _text(json.dumps(v, indent=2))
            if name == "samhati_fleet":
                return _text(fleet.summary())
            if name == "samhati_undo":
                lines = self.undo.undo(int(args.get("count") or 1))
                return _text("\n".join(lines) or "nothing to undo")
            out = self.registry.execute(name, args, self.ctx)
            return _text(out, out.startswith(("ERROR", "DENIED")))
        except Exception as e:
            return _text("ERROR: %s: %s" % (type(e).__name__, e), True)

    def _ask(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from . import agent as agent_mod
        try:
            ag = agent_mod.build(self.cfg, root=self.root, interactive=False)
        except RuntimeError as e:
            return _text(str(e), True)
        ag.session = self.session
        ag.gate = self.gate
        ag.ctx.gate = self.gate
        ag.ctx.session = self.session
        res = ag.run(args["task"], max_steps=args.get("max_steps"),
                     verify=args.get("verify"))
        body = res["text"] or "(no text)"
        body += "\n\n---\nstatus=%s steps=%s writes=%s verified=%s" % (
            res["status"], res["session"]["steps"], res["session"]["writes"], res["session"]["verified"])
        return _text(body, res["status"] != "done")

    # -- resources and prompts -------------------------------------------
    def resources(self) -> List[Dict[str, Any]]:
        out = [{"uri": "samhati://project", "name": "Project state",
                "description": "git state, branch, dirty flag and estate registry", "mimeType": "text/plain"}]
        for skill in self.skills.skills.values():
            out.append({"uri": "samhati://skill/%s" % skill.name, "name": skill.name,
                        "description": skill.description, "mimeType": "text/markdown"})
        return out

    def read_resource(self, uri: str) -> Dict[str, Any]:
        if uri == "samhati://project":
            return {"contents": [{"uri": uri, "mimeType": "text/plain", "text": fleet.summary()}]}
        if uri.startswith("samhati://skill/"):
            name = uri.rsplit("/", 1)[-1]
            skill = self.skills.load(name)
            if skill:
                return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": skill.body}]}
        raise KeyError(uri)

    def prompts(self) -> List[Dict[str, Any]]:
        return [{"name": s.name, "description": s.description or "agent skill"}
                for s in self.skills.skills.values()]

    def get_prompt(self, name: str) -> Dict[str, Any]:
        skill = self.skills.load(name)
        if not skill:
            raise KeyError(name)
        return {"description": skill.description,
                "messages": [{"role": "user", "content": {"type": "text", "text": skill.body}}]}

    # -- dispatch --------------------------------------------------------
    def handle(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        mid = req.get("id")
        method = req.get("method") or ""
        params = req.get("params") or {}

        if method == "initialize":
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": PROTOCOL if params.get("protocolVersion") in SUPPORTED else PROTOCOL,
                "capabilities": {"tools": {"listChanged": False},
                                 "resources": {"listChanged": False},
                                 "prompts": {"listChanged": False}},
                "serverInfo": {"name": "samhati", "version": __version__},
                "instructions": "Samhati is a coding agent with a deterministic risk gate and a real "
                                "verification step. Prefer samhati_ask for multi-file work, and "
                                "samhati_risk before any destructive shell command.",
            }}
        if method in ("notifications/initialized", "initialized"):
            return None
        if method == "ping":
            return {"jsonrpc": "2.0", "id": mid, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": mid, "result": {"tools": self.tool_list()}}
        if method == "tools/call":
            return {"jsonrpc": "2.0", "id": mid,
                    "result": self.call(params.get("name") or "", params.get("arguments") or {})}
        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": mid, "result": {"resources": self.resources()}}
        if method == "resources/read":
            try:
                return {"jsonrpc": "2.0", "id": mid, "result": self.read_resource(params.get("uri") or "")}
            except KeyError:
                return {"jsonrpc": "2.0", "id": mid,
                        "error": {"code": -32602, "message": "unknown resource"}}
        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": mid, "result": {"prompts": self.prompts()}}
        if method == "prompts/get":
            try:
                return {"jsonrpc": "2.0", "id": mid, "result": self.get_prompt(params.get("name") or "")}
            except KeyError:
                return {"jsonrpc": "2.0", "id": mid,
                        "error": {"code": -32602, "message": "unknown prompt"}}
        if mid is None:
            return None
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: " + method}}

    def serve(self, stream=None) -> None:
        stream = stream or sys.stdin
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except ValueError:
                self._error(None, -32700, "parse error")
                continue
            if isinstance(req, list):
                for one in req:
                    resp = self.handle(one)
                    if resp:
                        self._send(resp)
                continue
            resp = self.handle(req)
            if resp:
                self._send(resp)


def _text(text: str, is_error: bool = False) -> Dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def main(root: Optional[Path] = None) -> int:
    McpServer(root).serve()
    return 0
