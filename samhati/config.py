"""Configuration discovery, and the zero-setup provider scan.

Nothing here needs a key to run. `discover()` looks at the environment, at a
running sui gateway, and at a local Ollama, and returns what is actually
reachable. A route becomes usable by answering a probe, never because a URL was
written in a file.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

HOME = Path(os.environ.get("SAMHATI_HOME", Path.home() / ".samhati"))
CONFIG_NAME = "samhati.json"

# Environment variables we recognise, in the order we prefer them.
# (id, kind, base_url, key_env, default_model)
KEY_PROVIDERS: List[Dict[str, str]] = [
    {"id": "sui", "kind": "openai", "base_url": "http://127.0.0.1:8787/v1",
     "key_env": "SUI_API_KEY", "model": "sui"},
    {"id": "openai", "kind": "openai", "base_url": "https://api.openai.com/v1",
     "key_env": "OPENAI_API_KEY", "model": "gpt-4o-mini"},
    {"id": "anthropic", "kind": "anthropic", "base_url": "https://api.anthropic.com/v1",
     "key_env": "ANTHROPIC_API_KEY", "model": "claude-sonnet-4-20250514"},
    {"id": "gemini", "kind": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta",
     "key_env": "GEMINI_API_KEY", "model": "gemini-2.5-pro"},
    {"id": "groq", "kind": "openai", "base_url": "https://api.groq.com/openai/v1",
     "key_env": "GROQ_API_KEY", "model": "llama-3.3-70b-versatile"},
    {"id": "openrouter", "kind": "openai", "base_url": "https://openrouter.ai/api/v1",
     "key_env": "OPENROUTER_API_KEY", "model": "anthropic/claude-sonnet-4"},
    {"id": "deepseek", "kind": "openai", "base_url": "https://api.deepseek.com/v1",
     "key_env": "DEEPSEEK_API_KEY", "model": "deepseek-chat"},
    {"id": "together", "kind": "openai", "base_url": "https://api.together.xyz/v1",
     "key_env": "TOGETHER_API_KEY", "model": "Qwen/Qwen2.5-Coder-32B-Instruct"},
    {"id": "mistral", "kind": "openai", "base_url": "https://api.mistral.ai/v1",
     "key_env": "MISTRAL_API_KEY", "model": "codestral-latest"},
    {"id": "xai", "kind": "openai", "base_url": "https://api.x.ai/v1",
     "key_env": "XAI_API_KEY", "model": "grok-2-latest"},
    {"id": "cerebras", "kind": "openai", "base_url": "https://api.cerebras.ai/v1",
     "key_env": "CEREBRAS_API_KEY", "model": "qwen-3-coder-480b"},
    {"id": "ollama", "kind": "openai", "base_url": "http://127.0.0.1:11434/v1",
     "key_env": "", "model": "qwen2.5-coder:7b"},
    {"id": "llamacpp", "kind": "openai", "base_url": "http://127.0.0.1:8080/v1",
     "key_env": "", "model": "local"},
]

DEFAULT_PERMISSIONS = {
    "read": "allow",
    "write": "allow",
    "exec": "ask",
    "destructive": "deny",
}


def config_paths() -> List[Path]:
    """Where a config may live, highest priority first."""
    return [
        Path.cwd() / CONFIG_NAME,
        HOME / CONFIG_NAME,
    ]


def default_config() -> Dict[str, Any]:
    return {
        "provider": "auto",
        "model": "auto",
        "max_steps": 40,
        "context_tokens": 60000,
        "permissions": dict(DEFAULT_PERMISSIONS),
        "verify": True,
        "providers": {},
        "skills_dirs": [],
        "deny_paths": [],
    }


def load(project: Optional[Path] = None) -> Dict[str, Any]:
    """Merge defaults < user config < project config < env overrides."""
    cfg = default_config()
    paths = ([project / CONFIG_NAME] if project else []) + config_paths()
    for p in reversed(paths):
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except OSError as e:
                from . import problems
                problems.add("config", str(p), "unreadable: %s" % e,
                             "check the file's permissions")
                continue
            except ValueError as e:
                from . import problems
                problems.add("config", str(p), "invalid JSON: %s" % e,
                             "fix the syntax, or delete the file to use defaults")
                continue
            if isinstance(data, dict):
                cfg = _merge(cfg, data)
    if os.environ.get("SAMHATI_PROVIDER"):
        cfg["provider"] = os.environ["SAMHATI_PROVIDER"]
    if os.environ.get("SAMHATI_MODEL"):
        cfg["model"] = os.environ["SAMHATI_MODEL"]
    if os.environ.get("SAMHATI_MAX_STEPS"):
        try:
            cfg["max_steps"] = int(os.environ["SAMHATI_MAX_STEPS"])
        except ValueError:
            pass
    return cfg


def _merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def save(cfg: Dict[str, Any], path: Optional[Path] = None) -> Path:
    target = path or (HOME / CONFIG_NAME)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return target


def provider_specs(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The candidate routes, config overrides folded over the built-in table."""
    declared = cfg.get("providers") or {}
    specs: List[Dict[str, Any]] = []
    seen = set()
    for base in KEY_PROVIDERS:
        spec = dict(base)
        spec["api_key"] = os.environ.get(spec["key_env"], "") if spec["key_env"] else ""
        if base["id"] in declared:
            spec.update({k: v for k, v in declared[base["id"]].items() if v is not None})
        specs.append(spec)
        seen.add(base["id"])
    for pid, spec in declared.items():
        if pid in seen:
            continue
        spec = dict(spec)
        spec.setdefault("id", pid)
        spec.setdefault("kind", "openai")
        spec.setdefault("model", "default")
        if spec.get("key_env"):
            spec["api_key"] = os.environ.get(spec["key_env"], "")
        spec.setdefault("api_key", "")
        specs.append(spec)
    # An explicit OPENAI_BASE_URL wins over the built-in openai entry: that is
    # how sui, a proxy, or a company gateway announces itself.
    override = os.environ.get("OPENAI_BASE_URL") or os.environ.get("OPENAI_API_BASE")
    if override:
        for spec in specs:
            if spec["id"] == "openai":
                spec["base_url"] = override.rstrip("/")
                if not spec["api_key"]:
                    spec["api_key"] = os.environ.get("OPENAI_API_KEY", "local")
    return specs


def resolve(cfg: Dict[str, Any], specs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Pick a route without touching the network: named provider, else first with a key."""
    want = (cfg.get("provider") or "auto").lower()
    if want != "auto":
        for spec in specs:
            if spec["id"] == want:
                return spec
        return None
    for spec in specs:
        if spec.get("api_key"):
            return spec
    return None
