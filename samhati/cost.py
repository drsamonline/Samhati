"""What a run cost, stated honestly.

Two numbers matter and only one of them is exact:

  tokens   reported by the provider. Factual, and the number to trust.
  cost     derived from a price table that will go stale. Always an estimate, always
           labelled as one, and always overridable in config.

If a model is not in the table the cost is *unknown*, not zero. Reporting $0.00 for an
expensive model is worse than reporting nothing.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

# USD per 1,000,000 tokens: (input, output). List prices, checked 2026-12.
# They change. Override any of them under "cost": {"prices": {"model": [in, out]}}.
PRICES: Dict[str, Tuple[float, float]] = {
    # OpenAI
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "o4-mini": (1.10, 4.40),
    # Anthropic
    "claude-sonnet-4-20250514": (3.00, 15.00),
    "claude-3-5-haiku-20241022": (0.80, 4.00),
    # Google
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    # Open weights, hosted
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "deepseek-chat": (0.27, 1.10),
    "Qwen/Qwen2.5-Coder-32B-Instruct": (0.80, 0.80),
    "qwen-3-coder-480b": (0.60, 1.20),
    "codestral-latest": (0.30, 0.90),
    # Local: no bill, and saying so is more useful than a blank
    "qwen2.5-coder:7b": (0.0, 0.0),
    "local": (0.0, 0.0),
    "sui": (0.0, 0.0),
    "mock": (0.0, 0.0),
}

AS_OF = "2026-12"
FREE_HINTS = ("ollama", "llamacpp", "local", "sui", "mock")


def _undated(model: str) -> str:
    """`claude-sonnet-4-20250514` -> `claude-sonnet-4`."""
    import re
    return re.sub(r"-\d{8}$", "", (model or "").strip())


def normalise_usage(raw: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """One shape from three vendors. Missing means 0, and `known` says whether it was there."""
    raw = raw or {}
    prompt = (raw.get("prompt_tokens") or raw.get("input_tokens")
              or raw.get("promptTokenCount") or 0)
    completion = (raw.get("completion_tokens") or raw.get("output_tokens")
                  or raw.get("candidatesTokenCount") or 0)
    total = raw.get("total_tokens") or raw.get("totalTokenCount") or (prompt + completion)
    try:
        prompt, completion, total = int(prompt), int(completion), int(total)
    except (TypeError, ValueError):
        prompt = completion = total = 0
    return {"prompt": prompt, "completion": completion, "total": total,
            "known": bool(prompt or completion)}


def price_for(model: str, provider_id: str = "",
              overrides: Optional[Dict[str, Any]] = None) -> Optional[Tuple[float, float]]:
    """(input, output) per million tokens, or None when we do not know."""
    model = (model or "").strip()
    overrides = overrides or {}
    for table in (overrides, PRICES):
        if model in table:
            value = table[model]
            if isinstance(value, (list, tuple)) and len(value) == 2:
                return float(value[0]), float(value[1])
    # A dated variant must match its base: claude-sonnet-4-20250929 has no row, but
    # claude-sonnet-4-20250514 does, and the price is the same model.
    base = _undated(model)
    for name, value in list(overrides.items()) + list(PRICES.items()):
        if model.startswith(name) or name.startswith(model):
            return float(value[0]), float(value[1])
        if base and base == _undated(name):
            return float(value[0]), float(value[1])
    if provider_id in FREE_HINTS or any(h in model.lower() for h in FREE_HINTS):
        return 0.0, 0.0
    return None


def estimate(usage: Dict[str, int], model: str, provider_id: str = "",
             overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Cost in USD, or a stated reason it cannot be known."""
    price = price_for(model, provider_id, overrides)
    prompt = int(usage.get("prompt") or 0)
    completion = int(usage.get("completion") or 0)
    if price is None:
        return {"usd": None, "known": False, "model": model,
                "reason": "no list price for this model; add it under cost.prices"}
    inp, out = price
    usd = (prompt / 1_000_000.0) * inp + (completion / 1_000_000.0) * out
    return {"usd": round(usd, 6), "known": True, "model": model,
            "input_per_m": inp, "output_per_m": out, "as_of": AS_OF}


def format_usd(value: Optional[float]) -> str:
    if value is None:
        return "unknown"
    if value == 0:
        return "free"
    if value < 0.01:
        return "$%.4f" % value
    return "$%.2f" % value


def format_tokens(usage: Dict[str, int]) -> str:
    if not usage.get("known"):
        return "tokens unknown"
    return "%s in / %s out" % (format(usage.get("prompt", 0)), format(usage.get("completion", 0)))


def format_int(n: int) -> str:
    if n >= 1_000_000:
        return "%.1fM" % (n / 1_000_000.0)
    if n >= 1_000:
        return "%.1fk" % (n / 1_000.0)
    return str(n)
