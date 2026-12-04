"""Plugins: the fleet extends the agent without forking it.

A plugin is a directory with a `plugin.py` that defines `register(api)`. It can add
tools, and nothing else. It cannot change a gate, a permission, the risk classifier or
the verification rule.

Three rules make that safe enough to be worth having:

1. **Disabled until enabled.** A plugin is discovered and listed, never loaded, until its
   name is in `plugins.enabled` in config. Discovery is not consent.
2. **Inspect before you run.** `samhati plugins check` reads the source with `ast` and
   prints the tools it *would* register, without importing it. Importing is running.
3. **No elevation.** A plugin cannot register a `destructive` tool, and cannot register a
   tool that bypasses the gate. Every plugin tool goes through the same `gate.check()` as
   a built-in one.

A plugin is Python you chose to run. Samhati cannot sandbox Python, and pretending
otherwise would be the kind of lie this project exists to avoid.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import problems
from .gates import DESTRUCTIVE, EXEC, READ, TIERS, WRITE

def search_paths() -> List[Path]:
    """Resolved at call time, not at import time: a process that changes directory
    (an MCP server, a test) must still find the project's plugins."""
    return [Path.cwd() / ".samhati" / "plugins",
            Path.home() / ".samhati" / "plugins"]
ALLOWED_TIERS = {READ, WRITE, EXEC}          # destructive is deliberately absent
MANIFEST = "plugin.json"
ENTRY = "plugin.py"


class Plugin:
    def __init__(self, name: str, path: Path):
        self.name = name
        self.path = Path(path)
        self.entry = self.path / ENTRY
        self.manifest = self._read_manifest()
        self.error = ""
        self.tools: List[dict] = []

    def _read_manifest(self) -> Dict[str, Any]:
        try:
            return json.loads((self.path / MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @property
    def description(self) -> str:
        return str(self.manifest.get("description") or "")

    @property
    def version(self) -> str:
        return str(self.manifest.get("version") or "0.0.0")

    def declared_tools(self) -> List[dict]:
        """What this plugin says it registers, read without importing it."""
        try:
            tree = ast.parse(self.entry.read_text(encoding="utf-8"))
        except (OSError, SyntaxError) as e:
            self.error = "cannot parse %s: %s" % (self.entry, e)
            return []
        found: List[dict] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == "tool"):
                continue
            name = ""
            description = ""
            tier = EXEC
            if node.args and isinstance(node.args[0], ast.Constant):
                name = str(node.args[0].value)
            elif node.args and isinstance(node.args[0], ast.Constant):
                name = str(node.args[0].value)
            for kw in node.keywords:
                if kw.arg == "description" and isinstance(kw.value, ast.Constant):
                    description = str(kw.value.value)
                elif kw.arg == "tier" and isinstance(kw.value, ast.Constant):
                    tier = str(kw.value.value)
            if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                description = description or str(node.args[1].value)
            if name:
                found.append({"name": name, "description": description, "tier": tier})
        return found


class PluginApi:
    """The whole surface a plugin gets. Small on purpose."""

    def __init__(self, plugin: Plugin, registry):
        self.plugin = plugin
        self.registry = registry
        self.registered: List[str] = []

    def tool(self, name: str, description: str, parameters: Optional[dict] = None,
             tier: str = EXEC, fn=None):
        """Register a tool. `tier` may be read, write or exec — never destructive."""
        from .tools import Tool
        if not name or not name.replace("_", "").isalnum():
            raise ValueError("tool name must be alphanumeric with underscores: %r" % name)
        if tier not in ALLOWED_TIERS:
            raise PermissionError(
                "a plugin cannot register a %r tool; allowed tiers are %s"
                % (tier, ", ".join(sorted(ALLOWED_TIERS))))
        if fn is None:
            raise ValueError("tool %r has no function" % name)
        self.registry.add(Tool(name, "[plugin:%s] %s" % (self.plugin.name, description),
                               parameters or {"type": "object", "properties": {},
                                              "additionalProperties": False},
                               tier, fn))
        self.registered.append(name)
        return fn

    def log(self, message: str) -> None:
        problems.add("other", "plugin:%s" % self.plugin.name, str(message)[:200])


def discover() -> List[Plugin]:
    """Every plugin on disk, enabled or not. Discovery is not consent."""
    seen: Dict[str, Plugin] = {}
    for folder in search_paths():
        if not folder.is_dir():
            continue
        for child in sorted(folder.iterdir()):
            if not child.is_dir() or not (child / ENTRY).is_file():
                continue
            seen.setdefault(child.name, Plugin(child.name, child))
    return [seen[k] for k in sorted(seen)]


def find(name: str) -> Optional[Plugin]:
    return next((p for p in discover() if p.name == name), None)


def enabled_names(cfg: Dict[str, Any]) -> List[str]:
    return [str(n) for n in ((cfg.get("plugins") or {}).get("enabled") or [])]


def load(cfg: Dict[str, Any], registry, root: Optional[Path] = None) -> List[dict]:
    """Import and register the plugins the user has enabled. Returns a report."""
    report: List[dict] = []
    allowed = set(enabled_names(cfg))
    for plugin in discover():
        if plugin.name not in allowed:
            report.append({"plugin": plugin.name, "loaded": False,
                           "reason": "not enabled (samhati plugins enable %s)" % plugin.name})
            continue
        if not plugin.entry.is_file():
            report.append({"plugin": plugin.name, "loaded": False, "reason": "no plugin.py"})
            continue
        try:
            spec = importlib.util.spec_from_file_location(
                "samhati_plugin_%s" % plugin.name.replace("-", "_"), plugin.entry)
            if spec is None or spec.loader is None:
                raise ImportError("cannot load %s" % plugin.entry)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            api = PluginApi(plugin, registry)
            entry = getattr(module, "register", None)
            if not callable(entry):
                raise AttributeError("plugin.py defines no register(api)")
            entry(api)
            plugin.tools = plugin.declared_tools()
            report.append({"plugin": plugin.name, "loaded": True,
                           "tools": api.registered})
        except Exception as e:                       # noqa: BLE001
            # A broken plugin must not take the agent down with it.
            message = "%s: %s" % (type(e).__name__, e)
            problems.add("other", "plugin:%s failed to load" % plugin.name, message)
            report.append({"plugin": plugin.name, "loaded": False, "reason": message})
    return report


def set_enabled(name: str, on: bool, cfg: Dict[str, Any], path: Optional[Path] = None) -> Path:
    from . import config as config_mod
    plugin = find(name)
    if plugin is None:
        raise KeyError("no such plugin: %s" % name)
    names = enabled_names(cfg)
    if on and name not in names:
        names.append(name)
    if not on:
        names = [n for n in names if n != name]
    cfg = dict(cfg)
    cfg["plugins"] = dict(cfg.get("plugins") or {})
    cfg["plugins"]["enabled"] = names
    return config_mod.save(cfg, path or (config_mod.HOME / config_mod.CONFIG_NAME))


SCAFFOLD_PLUGIN = '''"""A Samhati plugin.

`register(api)` is the whole contract. Add tools with api.tool(...); nothing else is
available, and nothing else is needed.
"""


def register(api):
    api.tool(
        "hello",
        "Say hello to a name.",
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"], "additionalProperties": False},
        tier="read",
        fn=hello,
    )


def hello(ctx, args):
    return "hello, %s" % args.get("name", "world")
'''

SCAFFOLD_MANIFEST = {
    "name": "",
    "version": "0.1.0",
    "description": "",
    "author": "",
    "licence": "PolyForm-Noncommercial-1.0.0",
}

SCAFFOLD_README = """# {name}

A Samhati plugin.

## Install

```bash
samhati plugins enable {name}
```

## What it registers

Run `samhati plugins check {name}` to see the tools it adds without running it.

## Rules

- A plugin can add tools. It cannot change a gate, a permission or the verification rule.
- `destructive` is not an available tier for a plugin.
- This is Python you are choosing to run. Read it first.
"""


def scaffold(name: str, folder: Optional[Path] = None) -> Path:
    target = Path(folder or (Path.cwd() / ".samhati" / "plugins")) / name
    if target.exists():
        raise FileExistsError("%s already exists" % target)
    target.mkdir(parents=True)
    (target / ENTRY).write_text(SCAFFOLD_PLUGIN, encoding="utf-8")
    manifest = dict(SCAFFOLD_MANIFEST, name=name, description="A Samhati plugin")
    (target / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (target / "README.md").write_text(SCAFFOLD_README.format(name=name), encoding="utf-8")
    return target


def report_lines(cfg: Dict[str, Any]) -> List[str]:
    plugins = discover()
    if not plugins:
        return ["No plugins found. Samhati looks in: %s"
                % ", ".join(str(d) for d in search_paths()),
                "Create one with `samhati plugins new <name>`."]
    allowed = set(enabled_names(cfg))
    rows = ["%-20s %-8s %-8s %s" % ("plugin", "version", "state", "description")]
    for p in plugins:
        state = "enabled" if p.name in allowed else "disabled"
        rows.append("%-20s %-8s %-8s %s" % (p.name[:20], p.version[:8], state,
                                            (p.description or "")[:56]))
    rows.append("")
    rows.append("%d plugin(s). Enable one with `samhati plugins enable <name>`; "
                "inspect it first with `samhati plugins check <name>`." % len(plugins))
    return rows


def check_lines(name: str) -> Tuple[bool, List[str]]:
    plugin = find(name)
    if plugin is None:
        return False, ["no such plugin: %s" % name]
    declared = plugin.declared_tools()
    rows = ["%s %s — %s" % (plugin.name, plugin.version, plugin.description or "(no description)"),
            "path: %s" % plugin.entry, ""]
    if plugin.error:
        rows.append("could not be read: %s" % plugin.error)
        return False, rows
    if not declared:
        rows.append("registers no tools (no api.tool(...) calls found)")
        return True, rows
    rows.append("would register %d tool(s), read statically — it has not been imported:"
                % len(declared))
    rows.append("")
    rows.append("%-24s %-6s %s" % ("tool", "tier", "description"))
    bad = False
    for tool in declared:
        flag = ""
        if tool["tier"] not in ALLOWED_TIERS:
            flag = "  <- refused at load time"
            bad = True
        rows.append("%-24s %-6s %s%s" % (tool["name"][:24], tool["tier"],
                                         tool["description"][:60], flag))
    if bad:
        rows.append("")
        rows.append("A plugin may register read, write or exec tools. Destructive is refused.")
    return not bad, rows
