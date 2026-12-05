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
    def __init__(self, message: str, status: Optional[int] = None, retryable: bool = False,
                 retry_after: Optional[float] = None):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        #: seconds the server asked us to wait, when it said so
        self.retry_after = retry_after


TOOL_PROTOCOL = """You have no function calling on this route, so use this protocol instead.

To call a tool, reply with ONE fenced json block and nothing else after it:

```json
{"tool": "read_file", "args": {"path": "app.py"}}
```

For several calls in one turn, use a list:

```json
[{"tool": "glob", "args": {"pattern": "*.py"}}, {"tool": "read_file", "args": {"path": "a.py"}}]
```

The result of each call comes back as a message from role "tool". When you are done,
reply in plain text with no json block. Available tools:

%s
"""


def tool_protocol_messages(messages: List[Dict[str, Any]],
                           tools: Optional[List[dict]] = None) -> List[Dict[str, Any]]:
    """Prepend the JSON protocol to the system message, once."""
    listing = _tool_listing(tools or [])
    if not listing:
        return messages
    instruction = TOOL_PROTOCOL % listing
    out = list(messages)
    if out and out[0].get("role") == "system":
        out[0] = {"role": "system", "content": out[0]["content"] + "\n\n" + instruction}
    else:
        out.insert(0, {"role": "system", "content": instruction})
    return out


def _tool_listing(tools: List[dict]) -> str:
    rows = []
    for tool in tools:
        if isinstance(tool, dict) and "function" in tool:
            tool = tool["function"]
        name = tool.get("name") if isinstance(tool, dict) else None
        if not name:
            continue
        description = (tool.get("description") or "").split("\n")[0][:110]
        params = sorted(((tool.get("parameters") or {}).get("properties") or {}).keys())
        rows.append("- %s(%s): %s" % (name, ", ".join(params[:6]), description))
    return "\n".join(rows)


CALL_BLOCK = __import__("re").compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", __import__("re").S)


def _balanced_spans(raw: str):
    """Every top-level {...} or [...] span in the text, in order."""
    spans = []
    depth = 0
    start = -1
    for index, char in enumerate(raw):
        if char in "{[":
            if depth == 0:
                start = index
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0 and start != -1:
                spans.append((start, index + 1))
                start = -1
            elif depth < 0:
                depth = 0
    return spans


def parse_tool_calls(text: str):
    """Find the tool call(s) in a reply. Returns (calls, text_without_them).

    Three shapes are accepted, because free and small models produce all of them: a
    fenced json block, a bare object, and a bare array. A nested `args` object defeats any
    single regex, so the candidates are found by balancing braces and then parsed.
    """
    import json as _json
    raw = text or ""
    fenced = CALL_BLOCK.search(raw)
    candidates = [(fenced.start(1), fenced.end(1))] if fenced else []
    candidates += _balanced_spans(raw)

    for begin, end in candidates:
        try:
            data = _json.loads(raw[begin:end])
        except ValueError:
            continue
        items = data if isinstance(data, list) else [data]
        calls = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            name = item.get("tool") or item.get("name")
            if not name:
                continue
            args = item.get("args") or item.get("arguments") or {}
            calls.append({"id": "json-%d" % index, "name": str(name),
                          "arguments": args if isinstance(args, str) else _json.dumps(args)})
        if calls:
            # remove the whole fenced block, not just its contents, or the fence markers
            # come back as the assistant's reply
            cut_from = fenced.start() if fenced and begin >= fenced.start(1) else begin
            cut_to = fenced.end() if fenced and begin >= fenced.start(1) else end
            remainder = (raw[:cut_from] + raw[cut_to:]).strip()
            return calls, remainder
    return [], raw


def _retry_after(headers) -> Optional[float]:
    """`Retry-After` in seconds, or the delay a 429 body asks for.

    A free tier's rate limit is usually 20-60 seconds. Retrying after one second, as this
    client used to, spends the attempt and hits the same wall.
    """
    if not headers:
        return None
    try:
        value = headers.get("Retry-After") or headers.get("retry-after")
    except AttributeError:
        return None
    if value is None:
        return None
    try:
        return max(0.0, float(str(value).strip()))
    except ValueError:
        return None


def _sse(url: str, payload: dict, headers: Dict[str, str], timeout: int = 120):
    """Yield the `data:` payload of each server-sent event, decoded.

    One reader for three vendors: they all send `data: {...}` lines, and differ only in
    what is inside. `[DONE]` ends the stream. A comment line starts with a colon.
    """
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "text/event-stream")
    req.add_header("User-Agent", USER_AGENT)
    for k, v in headers.items():
        if v:
            req.add_header(k, v)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:600]
        except Exception:
            pass
        raise ProviderError("HTTP %s from %s: %s" % (e.code, url.split("?")[0], detail),
                            status=e.code, retryable=e.code >= 500 or e.code == 429,
                        retry_after=_retry_after(getattr(e, "headers", None)))
    except (urllib.error.URLError, socket.timeout, TimeoutError) as e:
        raise ProviderError("transport error reaching %s: %s" % (url.split("?")[0], e),
                            retryable=True)
    try:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("data:"):
                payload_text = line[5:].strip()
                if payload_text == "[DONE]":
                    return
                try:
                    yield json.loads(payload_text)
                except ValueError:
                    continue
    finally:
        try:
            resp.close()
        except Exception:
            pass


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
            retry_after=_retry_after(getattr(e, "headers", None)),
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
    #: set when the route rejects `tools`, so later turns skip the attempt
    tools_unsupported = False

    def chat(self, messages: List[Dict[str, Any]], tools: Optional[List[dict]] = None,
             max_tokens: int = 4096, temperature: float = 0.2,
             attempts: int = 3) -> Dict[str, Any]:
        if self.resting:
            raise ProviderError("%s is resting after a failure" % self.id, retryable=True)
        last: Optional[ProviderError] = None
        for attempt in range(max(1, attempts)):
            try:
                self.calls += 1
                if tools and self.tools_unsupported:
                    return self._chat_without_tools(messages, tools, max_tokens, temperature)
                return self._chat(messages, tools, max_tokens, temperature)
            except ProviderError as e:
                last = e
                # A route that does not accept `tools` is not failing — it is answering
                # a different question. Fall back once and carry on.
                if tools and self._tools_rejected(e):
                    self.tools_unsupported = True
                    try:
                        return self._chat_without_tools(messages, tools, max_tokens, temperature)
                    except ProviderError as inner:
                        last = inner
                if not e.retryable or attempt == attempts - 1:
                    if e.retryable:
                        self.rest(int(e.retry_after or 60))
                    raise
                time.sleep(self._wait(e, attempt))
        raise last or ProviderError("no attempt made")

    def _wait(self, error: "ProviderError", attempt: int) -> float:
        """What the server asked for, or a backoff that a rate limit can survive."""
        if error.retry_after:
            return min(120.0, error.retry_after)
        if error.status == 429:
            # free tiers rarely say how long; 2s, 8s, 20s beats 1s, 2s
            return (2.0, 8.0, 20.0)[min(attempt, 2)]
        return min(8.0, 2.0 ** attempt)

    @staticmethod
    def _tools_rejected(error: "ProviderError") -> bool:
        text = str(error).lower()
        return (error.status in (400, 404, 422, 501)
                and ("tool" in text or "function" in text or "not supported" in text))

    def _chat_without_tools(self, messages: List[Dict[str, Any]], tools: List[dict],
                            max_tokens: int, temperature: float) -> Dict[str, Any]:
        """Ask for a JSON object instead of a function call, and parse it back out.

        Plenty of free and small local models have no function calling. Without this the
        agent cannot take a single action on them.
        """
        prepared = tool_protocol_messages(messages, tools)
        result = self._chat(prepared, None, max_tokens, temperature)
        text = result.get("text") or ""
        calls, remainder = parse_tool_calls(text)
        if calls:
            result["tool_calls"] = calls
            result["text"] = remainder
        return result

    #: whether this route can stream. Mock and anything unknown answer False, and the
    #: loop falls back to one complete response rather than pretending to stream.
    supports_stream = False

    def stream(self, messages: List[Dict[str, Any]], tools: Optional[List[dict]] = None,
               max_tokens: int = 4096, temperature: float = 0.2):
        """Yield {"type": "text", "text": delta} as tokens arrive, then one
        {"type": "done", "result": {...}} with the same shape chat() returns.

        The default implementation makes one blocking call and yields the whole text:
        identical result, no incremental output. A caller must never have to care.
        """
        result = self.chat(messages, tools, max_tokens, temperature)
        if result.get("text"):
            yield {"type": "text", "text": result["text"]}
        yield {"type": "done", "result": result}

    def _chat(self, messages, tools, max_tokens, temperature) -> Dict[str, Any]:
        raise NotImplementedError


# --------------------------------------------------------------------------
# OpenAI-compatible: the widest net. sui, OpenAI, Groq, OpenRouter, DeepSeek,
# Together, Mistral, xAI, Cerebras, Ollama and llama.cpp all speak this.
# --------------------------------------------------------------------------
class OpenAICompat(Provider):
    supports_stream = True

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

    def stream(self, messages, tools=None, max_tokens=4096, temperature=0.2):
        payload: Dict[str, Any] = {
            "model": self.model, "messages": messages, "max_tokens": max_tokens,
            "temperature": temperature, "stream": True,
        }
        if tools:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]
            payload["tool_choice"] = "auto"
        text_parts: List[str] = []
        calls: Dict[int, Dict[str, str]] = {}
        usage: Dict[str, Any] = {}
        model = self.model
        for chunk in _sse(self.base_url + "/chat/completions", payload, self._headers(), self.timeout):
            if chunk.get("model"):
                model = chunk["model"]
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                piece = delta.get("content")
                if piece:
                    text_parts.append(piece)
                    yield {"type": "text", "text": piece}
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index") or 0)
                    slot = calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] = fn["name"]
                    if fn.get("arguments"):
                        slot["arguments"] += fn["arguments"]
        ordered = [{"id": calls[i]["id"] or "call_%d" % i,
                    "name": calls[i]["name"],
                    "arguments": calls[i]["arguments"] or "{}"}
                   for i in sorted(calls)]
        yield {"type": "done", "result": {"text": "".join(text_parts), "tool_calls": ordered,
                                          "usage": usage, "model": model, "raw": {}}}


# --------------------------------------------------------------------------
class AnthropicProvider(Provider):
    supports_stream = True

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

    def stream(self, messages, tools=None, max_tokens=4096, temperature=0.2):
        system_parts, converted = [], []
        for m in messages:
            role = m.get("role")
            if role == "system":
                system_parts.append(m.get("content") or "")
            elif role == "tool":
                converted.append({"role": "user", "content": [{
                    "type": "tool_result", "tool_use_id": m.get("tool_call_id") or "",
                    "content": m.get("content") or ""}]})
            elif role == "assistant" and m.get("tool_calls"):
                blocks: List[dict] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for c in m["tool_calls"]:
                    try:
                        args = json.loads(c.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    blocks.append({"type": "tool_use", "id": c.get("id"),
                                   "name": c.get("name"), "input": args})
                converted.append({"role": "assistant", "content": blocks})
            else:
                converted.append({"role": role, "content": m.get("content") or ""})

        payload: Dict[str, Any] = {"model": self.model, "max_tokens": max_tokens,
                                   "temperature": temperature, "messages": converted,
                                   "stream": True}
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if tools:
            payload["tools"] = [{"name": t["name"], "description": t.get("description", ""),
                                 "input_schema": t.get("parameters") or {"type": "object",
                                                                         "properties": {}}}
                                for t in tools]
        headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
        text_parts: List[str] = []
        blocks: Dict[int, Dict[str, Any]] = {}
        usage: Dict[str, Any] = {}
        for event in _sse(self.base_url + "/messages", payload, headers, self.timeout):
            kind = event.get("type")
            if kind == "content_block_start":
                block = event.get("content_block") or {}
                if block.get("type") == "tool_use":
                    blocks[int(event.get("index") or 0)] = {
                        "id": block.get("id") or "", "name": block.get("name") or "",
                        "arguments": ""}
            elif kind == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    text_parts.append(delta["text"])
                    yield {"type": "text", "text": delta["text"]}
                elif delta.get("type") == "input_json_delta":
                    slot = blocks.setdefault(int(event.get("index") or 0),
                                             {"id": "", "name": "", "arguments": ""})
                    slot["arguments"] += delta.get("partial_json") or ""
            elif kind == "message_start":
                usage.update((event.get("message") or {}).get("usage") or {})
            elif kind == "message_delta":
                usage.update(event.get("usage") or {})
        calls = [{"id": blocks[i]["id"] or "call_%d" % i, "name": blocks[i]["name"],
                  "arguments": blocks[i]["arguments"] or "{}"} for i in sorted(blocks)]
        yield {"type": "done", "result": {"text": "".join(text_parts), "tool_calls": calls,
                                          "usage": usage, "model": self.model, "raw": {}}}


# --------------------------------------------------------------------------
class GeminiProvider(Provider):
    supports_stream = True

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

    def stream(self, messages, tools=None, max_tokens=4096, temperature=0.2):
        # Gemini streams the same body with alt=sse; a functionCall arrives whole.
        system_parts, contents = [], []
        for m in messages:
            role = m.get("role")
            if role == "system":
                system_parts.append(m.get("content") or "")
            elif role == "tool":
                contents.append({"role": "user", "parts": [{"functionResponse": {
                    "name": m.get("name") or "tool",
                    "response": {"content": m.get("content") or ""}}}]})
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
                "name": t["name"], "description": t.get("description", ""),
                "parameters": t.get("parameters") or {"type": "object", "properties": {}}}
                for t in tools]}]
        url = "%s/models/%s:streamGenerateContent?alt=sse&key=%s" % (
            self.base_url, self.model, self.api_key)
        text_parts: List[str] = []
        calls: List[Dict[str, str]] = []
        usage: Dict[str, Any] = {}
        for chunk in _sse(url, payload, {}, self.timeout):
            if chunk.get("usageMetadata"):
                usage = chunk["usageMetadata"]
            for cand in chunk.get("candidates") or []:
                for part in (cand.get("content") or {}).get("parts", []):
                    if part.get("text"):
                        text_parts.append(part["text"])
                        yield {"type": "text", "text": part["text"]}
                    if part.get("functionCall"):
                        fc = part["functionCall"]
                        calls.append({"id": "call_%d" % len(calls), "name": fc.get("name") or "",
                                      "arguments": json.dumps(fc.get("args") or {})})
        yield {"type": "done", "result": {"text": "".join(text_parts), "tool_calls": calls,
                                          "usage": usage, "model": self.model, "raw": {}}}


def build(spec: Dict[str, Any], model: Optional[str] = None, timeout: int = 120) -> Provider:
    kind = (spec.get("kind") or "openai").lower()
    if kind == "anthropic":
        return AnthropicProvider(spec, model, timeout)
    if kind == "gemini":
        return GeminiProvider(spec, model, timeout)
    return OpenAICompat(spec, model, timeout)


class Chain:
    """Several routes, tried in order. Free first, paid as the fallback.

    The point is that a free tier's rate limit should not end the run — but nothing is
    tried that you did not list, and the run says which route answered. The choice is
    sticky: once a route works, the next turn starts there instead of re-probing a free
    tier that is still resting.
    """

    supports_stream = False

    def __init__(self, providers: List[Provider], on_switch=None):
        if not providers:
            raise ProviderError("a chain needs at least one route")
        self.providers = providers
        self.current = 0
        self.on_switch = on_switch
        self.tried: List[Dict[str, Any]] = []

    @property
    def id(self) -> str:
        return self.providers[self.current].id

    @property
    def model(self) -> str:
        return self.providers[self.current].model

    @property
    def spec(self) -> Dict[str, Any]:
        return self.providers[self.current].spec

    @property
    def calls(self) -> int:
        return sum(getattr(p, "calls", 0) for p in self.providers)

    def chat(self, messages, tools=None, max_tokens=4096, temperature=0.2,
             attempts: int = 3) -> Dict[str, Any]:
        last: Optional[Exception] = None
        order = list(range(self.current, len(self.providers))) + \
            list(range(0, self.current))
        for index in order:
            provider = self.providers[index]
            try:
                result = provider.chat(messages, tools, max_tokens, temperature,
                                       attempts=attempts)
            except ProviderError as e:
                # A 401 is a bad key, not a busy route: moving on is right, but say so.
                self.tried.append({"route": provider.id, "ok": False,
                                   "why": str(e)[:120]})
                last = e
                continue
            if index != self.current:
                if self.on_switch:
                    self.on_switch(self.providers[self.current].id, provider.id)
                self.current = index
            self.tried.append({"route": provider.id, "ok": True})
            result["route"] = provider.id
            return result
        raise last or ProviderError("no route in the chain answered")

    def stream(self, messages, tools=None, max_tokens=4096, temperature=0.2):
        result = self.chat(messages, tools, max_tokens, temperature)
        if result.get("text"):
            yield {"type": "text", "text": result["text"]}
        yield {"type": "done", "result": result}


def build_chain(specs: List[Dict[str, Any]], model: Optional[str] = None,
                on_switch=None) -> Chain:
    built = [build(spec, model if model not in (None, "auto") else None) for spec in specs]
    return Chain(built, on_switch=on_switch)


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
