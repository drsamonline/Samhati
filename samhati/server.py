"""Samhati as an OpenAI-compatible endpoint.

    samhati serve --port 8788

Then anything that speaks OpenAI can point at it:

    export OPENAI_BASE_URL=http://127.0.0.1:8788/v1
    export OPENAI_API_KEY=samhati

It is a thin, honest proxy in front of whatever route you configured — sui,
a hosted provider, or a local model — with /v1/models and /health so a client can
discover what is actually answering.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from . import __version__, config as config_mod, providers


def _openai_shape(resp: Dict[str, Any], model: str) -> Dict[str, Any]:
    calls = []
    for c in resp.get("tool_calls") or []:
        calls.append({"id": c.get("id") or "call_" + uuid.uuid4().hex[:8], "type": "function",
                      "function": {"name": c.get("name"), "arguments": c.get("arguments") or "{}"}})
    msg: Dict[str, Any] = {"role": "assistant", "content": resp.get("text") or None}
    if calls:
        msg["tool_calls"] = calls
    usage = resp.get("usage") or {}
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex[:24],
        "object": "chat.completion",
        "created": int(time.time()),
        "model": resp.get("model") or model,
        "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if calls else "stop"}],
        "usage": {
            "prompt_tokens": int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or usage.get("output_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
        },
    }


def make_handler(provider, cfg: Dict[str, Any]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "samhati/" + __version__

        def log_message(self, fmt, *args):  # quiet by default
            pass

        def _json(self, code: int, body: Dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path.rstrip("/") in ("/health", "/v1/health"):
                return self._json(200, {"ok": True, "provider": provider.id, "model": provider.model,
                                        "resting": provider.resting, "version": __version__})
            if self.path.rstrip("/") in ("/v1/models", "/models"):
                return self._json(200, {"object": "list", "data": [{
                    "id": provider.model, "object": "model", "owned_by": provider.id}]})
            return self._json(404, {"error": {"message": "not found"}})

        def do_POST(self):
            if self.path.rstrip("/") not in ("/v1/chat/completions", "/chat/completions"):
                return self._json(404, {"error": {"message": "not found"}})
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json(400, {"error": {"message": "invalid JSON"}})
            messages = body.get("messages") or []
            tools = []
            for t in body.get("tools") or []:
                fn = t.get("function") or t
                tools.append({"name": fn.get("name"), "description": fn.get("description", ""),
                              "parameters": fn.get("parameters") or {"type": "object", "properties": {}}})
            if body.get("stream") and getattr(provider, "supports_stream", False):
                return self._stream(messages, tools or None, body)
            try:
                resp = provider.chat(messages, tools=tools or None,
                                     max_tokens=int(body.get("max_tokens") or 4096),
                                     temperature=float(body.get("temperature") or 0.2))
            except Exception as e:
                return self._json(502, {"error": {"message": str(e), "type": "provider_error"}})
            return self._json(200, _openai_shape(resp, body.get("model") or provider.model))

        def _stream(self, messages, tools, body):
            """Server-sent events in the OpenAI chunk shape, forwarded as they arrive."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            # No "Connection: keep-alive": the handler speaks HTTP/1.0 and closes when
            # it returns, so promising otherwise leaves the client waiting for a body
            # that will never end.
            self.end_headers()
            cid = "chatcmpl-" + uuid.uuid4().hex[:24]
            model = body.get("model") or provider.model
            index = 0

            def send(delta, finish=None):
                chunk = {"id": cid, "object": "chat.completion.chunk",
                         "created": int(time.time()), "model": model,
                         "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode("utf-8"))
                self.wfile.flush()

            try:
                send({"role": "assistant", "content": ""})
                for event in provider.stream(messages, tools=tools,
                                             max_tokens=int(body.get("max_tokens") or 4096),
                                             temperature=float(body.get("temperature") or 0.2)):
                    if event.get("type") == "text":
                        send({"content": event["text"]})
                    elif event.get("type") == "done":
                        for call in event["result"].get("tool_calls") or []:
                            send({"tool_calls": [{
                                "index": index, "id": call.get("id") or "call_%d" % index,
                                "type": "function",
                                "function": {"name": call.get("name"),
                                             "arguments": call.get("arguments") or "{}"}}]})
                            index += 1
                send({}, finish="tool_calls" if index else "stop")
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception as e:                      # noqa: BLE001
                try:
                    send({"content": "\n[stream error: %s]" % e}, finish="stop")
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

    return Handler


def serve(host: str = "127.0.0.1", port: int = 8788, cfg: Optional[Dict[str, Any]] = None,
          provider=None) -> ThreadingHTTPServer:
    cfg = cfg or config_mod.load()
    if provider is None:
        specs = config_mod.provider_specs(cfg)
        spec = config_mod.resolve(cfg, specs)
        if spec is None:
            raise RuntimeError("No provider configured. Run `samhati setup` or set an API key.")
        provider = providers.build(spec, None if cfg.get("model") in (None, "auto") else cfg.get("model"))
    httpd = ThreadingHTTPServer((host, port), make_handler(provider, cfg))
    httpd.daemon_threads = True
    return httpd


def main(host: str = "127.0.0.1", port: int = 8788) -> int:
    httpd = serve(host, port)
    print("samhati serving on http://%s:%d/v1  (Ctrl-C to stop)" % (host, port))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
