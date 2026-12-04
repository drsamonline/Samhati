"""One interface, many vendors.

`chat(messages, tools)` returns {text, tool_calls, usage}. Three wire formats
cover everything: OpenAI-compatible (sui, OpenAI, Groq, OpenRouter, DeepSeek,
Together, Mistral, xAI, Cerebras, Ollama, llama.cpp), Anthropic, and Gemini.

The routing discipline is sui's: a route is usable because it answered, a 401 is
never retried (a bad key never rests a route), a 5xx or transport error rests the
route for a while, and a paid route is never silently chosen.
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

USER_AGENT = "samhati/0.1"


class ProviderError(RuntimeError):
    def __init__(self, message: str, status: Optional[int] = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


def _post(url: str, payload: dict, headers: Dict[str, str], timeout: int = 120) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", USER_AGENT)
    for k, v in headers.items():
        if v:
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:600]
        except Exception:
            pass
        raise ProviderError(
            "HTTP %s from %s: %s" % (e.code, url.split("?")[0], detail),
            status=e.code,
            retryable=e.code >= 500 or e.code == 429,
        )
    except (urllib.error.URLError, socket.timeout, TimeoutError) as e:
        raise ProviderError("transport error reaching %s: %s" % (url.split("?")[0], e), retryable=True)


class Provider:
    """Base route. Subclasses translate the internal (OpenAI-shaped) messages."""

    def __init__(self, spec: Dict[str, Any], model: Optional[str] = None, timeout: int = 120):
        self.spec = spec
        self.id = spec.get("id", "provider")
        self.kind = spec.get("kind", "openai")
        self.base_url = (spec.get("base_url") or "").rstrip("/")
        self.api_key = spec.get("api_key") or ""
        self.model = model or spec.get("model") or "default"
        self.timeout = timeout
        self._rest_until = 0.0
        self.calls = 0

    # -- health -----------------------------------------------------------
    @property
    def resting(self) -> bool:
        return time.monotonic() < self._rest_until

    def rest(self, seconds: int = 60) -> None:
        self._rest_until = time.monotonic() + seconds

    def probe(self) -> Dict[str, Any]:
        """One real round trip. That is the only proof a route works."""
        try:
            out = self.chat([{"role": "user", "content": "Reply with the single word: ok"}], max_tokens=8)
            return {"id": self.id, "model": self.model, "ok": True, "text": (out.get("text") or "")[:40]}
        except ProviderError as e:
            return {"id": self.id, "model": self.model, "ok": False, "error": str(e)[:200],
                    "status": e.status}

    # -- the one method that matters --------------------------------------
    def chat(self, messages: List[Dict[str, Any]], tools: Optional[List[dict]] = None,
             max_tokens: int = 4096, temperature: float = 0.2, attempts: int = 2) -> Dict[str, Any]:
        if self.resting:
            raise ProviderError("%s is resting after a failure" % self.id, retryable=True)
        last: Optional[ProviderError] = None
        for attempt in range(max(1, attempts)):
            try:
                self.calls += 1
                return self._chat(messages, tools, max_tokens, temperature)
            except ProviderError as e:
                last = e
                if not e.retryable or attempt == attempts - 1:
                    if e.retryable:
                        self.rest(60)
                    raise
                time.sleep(min(4, 1 + attempt))
        raise last or ProviderError("no attempt made")

    def _chat(self, messages, tools, max_tokens, temperature) -> Dict[str, Any]:
        raise NotImplementedError


# --------------------------------------------------------------------------
# OpenAI-compatible: the widest net. sui, OpenAI, Groq, OpenRouter, DeepSeek,
# Together, Mistral, xAI, Cerebras, Ollama and llama.cpp all speak this.
# --------------------------------------------------------------------------
class OpenAICompat(Provider):
    def _headers(self) -> Dict[str, str]:
        h = {}
        if self.api_key:
            h["Authorization"] = "Bearer " + self.api_key
        return h

    def _chat(self, messages, tools, max_tokens, temperature):
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]
            payload["tool_choice"] = "auto"
        data = _post(self.base_url + "/chat/completions", payload, self._headers(), self.timeout)
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError):
            raise ProviderError("unexpected response shape: %s" % json.dumps(data)[:300])
        calls = []
        for c in msg.get("tool_calls") or []:
            fn = c.get("function") or {}
            calls.append({
                "id": c.get("id") or "call_%d" % len(calls),
                "name": fn.get("name") or "",
                "arguments": fn.get("arguments") or "{}",
            })
        return {
            "text": msg.get("content") or "",
            "tool_calls": calls,
            "usage": data.get("usage") or {},
            "model": data.get("model") or self.model,
            "raw": data,
        }


# --------------------------------------------------------------------------
class AnthropicProvider(Provider):
    def _chat(self, messages, tools, max_tokens, temperature):
        system_parts, converted = [], []
        for m in messages:
            role = m.get("role")
            if role == "system":
                system_parts.append(m.get("content") or "")
            elif role == "tool":
                converted.append({
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": m.get("tool_call_id") or "",
                        "content": m.get("content") or "",
                    }],
                })
            elif role == "assistant" and m.get("tool_calls"):
                blocks: List[dict] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for c in m["tool_calls"]:
                    try:
                        args = json.loads(c.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    blocks.append({"type": "tool_use", "id": c.get("id"), "name": c.get("name"), "input": args})
                converted.append({"role": "assistant", "content": blocks})
            else:
                converted.append({"role": role, "content": m.get("content") or ""})

        payload: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": converted,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if tools:
            payload["tools"] = [{
                "name": t["name"],
                "description": t.get("description", ""),
                "input_schema": t.get("parameters") or {"type": "object", "properties": {}},
            } for t in tools]
        headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
        data = _post(self.base_url + "/messages", payload, headers, self.timeout)
        text_parts, calls = [], []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(block.get("text") or "")
            elif block.get("type") == "tool_use":
                calls.append({
                    "id": block.get("id") or "call_%d" % len(calls),
                    "name": block.get("name") or "",
                    "arguments": json.dumps(block.get("input") or {}),
                })
        return {
            "text": "".join(text_parts),
            "tool_calls": calls,
            "usage": data.get("usage") or {},
            "model": data.get("model") or self.model,
            "raw": data,
        }


# --------------------------------------------------------------------------
class GeminiProvider(Provider):
    def _chat(self, messages, tools, max_tokens, temperature):
        system_parts, contents = [], []
        for m in messages:
            role = m.get("role")
            if role == "system":
                system_parts.append(m.get("content") or "")
            elif role == "tool":
                contents.append({"role": "user", "parts": [{
                    "functionResponse": {
                        "name": m.get("name") or "tool",
                        "response": {"content": m.get("content") or ""},
                    }
                }]})
            elif role == "assistant":
                parts: List[dict] = []
                if m.get("content"):
                    parts.append({"text": m["content"]})
                for c in m.get("tool_calls") or []:
                    try:
                        args = json.loads(c.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    parts.append({"functionCall": {"name": c.get("name"), "args": args}})
                if parts:
                    contents.append({"role": "model", "parts": parts})
            else:
                contents.append({"role": "user", "parts": [{"text": m.get("content") or ""}]})

        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": temperature},
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        if tools:
            payload["tools"] = [{"functionDeclarations": [{
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("parameters") or {"type": "object", "properties": {}},
            } for t in tools]}]
        url = "%s/models/%s:generateContent?key=%s" % (self.base_url, self.model, self.api_key)
        data = _post(url, payload, {}, self.timeout)
        text_parts, calls = [], []
        try:
            candidate = (data.get("candidates") or [])[0]
            for part in candidate.get("content", {}).get("parts", []):
                if "text" in part:
                    text_parts.append(part["text"])
                if "functionCall" in part:
                    fc = part["functionCall"]
                    calls.append({
                        "id": "call_%d" % len(calls),
                        "name": fc.get("name") or "",
                        "arguments": json.dumps(fc.get("args") or {}),
                    })
        except (IndexError, AttributeError):
            raise ProviderError("unexpected response shape: %s" % json.dumps(data)[:300])
        return {
            "text": "".join(text_parts),
            "tool_calls": calls,
            "usage": data.get("usageMetadata") or {},
            "model": self.model,
            "raw": data,
        }


def build(spec: Dict[str, Any], model: Optional[str] = None, timeout: int = 120) -> Provider:
    kind = (spec.get("kind") or "openai").lower()
    if kind == "anthropic":
        return AnthropicProvider(spec, model, timeout)
    if kind == "gemini":
        return GeminiProvider(spec, model, timeout)
    return OpenAICompat(spec, model, timeout)


class MockProvider(Provider):
    """A provider that answers from a script. Used by the test suite, and by
    `samhati doctor` when you want to prove the loop without spending a token."""

    def __init__(self, script: Optional[List[Dict[str, Any]]] = None):
        super().__init__({"id": "mock", "kind": "mock", "base_url": "", "model": "mock"})
        self.script = list(script or [])
        self.seen: List[Dict[str, Any]] = []

    def _chat(self, messages, tools, max_tokens, temperature):
        self.seen.append({"messages": list(messages), "tools": tools})
        if self.script:
            step = self.script.pop(0)
        else:
            step = {"text": "ok", "tool_calls": []}
        return {"text": step.get("text", ""), "tool_calls": step.get("tool_calls", []),
                "usage": {}, "model": "mock", "raw": {}}
