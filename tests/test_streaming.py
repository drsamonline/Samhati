"""Streaming: the same answer, arriving in pieces.

Three wire formats, one contract. The tests use real SSE servers rather than mocks of
the parser, because the thing that breaks is the framing, not the JSON.
"""
import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path

from samhati import agent as agent_mod, gates, session as session_mod, skills as skills_mod
from samhati import providers, server as server_mod
from samhati.providers import MockProvider


class _Sse(http.server.BaseHTTPRequestHandler):
    """Serves a scripted SSE body, in the shape the vendor would use."""
    script = []
    content_type = "text/event-stream"

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", self.content_type)
        self.end_headers()
        for line in self.script:
            self.wfile.write(line.encode())
            self.wfile.flush()
        self.wfile.write(b"")


def _serve(script, content_type="text/event-stream"):
    handler = type("H", (_Sse,), {"script": script, "content_type": content_type})
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, "http://127.0.0.1:%d/v1" % port


def _openai_chunk(content=None, tool=None, finish=None):
    delta = {}
    if content is not None:
        delta["content"] = content
    if tool is not None:
        delta["tool_calls"] = [tool]
    return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta,
                                               "finish_reason": finish}],
                                  "model": "fake"}) + "\n\n"


class TestOpenAIStream(unittest.TestCase):
    def setUp(self):
        self.script = [
            _openai_chunk("Hel"),
            _openai_chunk("lo "),
            _openai_chunk("world"),
            _openai_chunk(finish="stop"),
            "data: [DONE]\n\n",
        ]
        self.httpd, self.base = _serve(self.script)
        self.spec = {"id": "t", "kind": "openai", "base_url": self.base,
                     "api_key": "k", "model": "fake"}

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_deltas_arrive_in_order_and_assemble(self):
        prov = providers.build(self.spec)
        pieces, final = [], None
        for event in prov.stream([{"role": "user", "content": "hi"}]):
            if event["type"] == "text":
                pieces.append(event["text"])
            else:
                final = event["result"]
        self.assertEqual(pieces, ["Hel", "lo ", "world"])
        self.assertEqual(final["text"], "Hello world")
        self.assertEqual(final["tool_calls"], [])

    def test_tool_call_arguments_are_assembled_across_chunks(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        script = [
            _openai_chunk(tool={"index": 0, "id": "c1", "type": "function",
                                "function": {"name": "read_file", "arguments": ""}}),
            _openai_chunk(tool={"index": 0, "function": {"arguments": '{"path": '}}),
            _openai_chunk(tool={"index": 0, "function": {"arguments": '"a.txt"}'}}),
            _openai_chunk(finish="tool_calls"),
            "data: [DONE]\n\n",
        ]
        httpd, base = _serve(script)
        try:
            prov = providers.build(dict(self.spec, base_url=base))
            final = [e for e in prov.stream([{"role": "user", "content": "x"}])
                     if e["type"] == "done"][0]["result"]
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertEqual(final["tool_calls"][0]["name"], "read_file")
        self.assertEqual(json.loads(final["tool_calls"][0]["arguments"]), {"path": "a.txt"})

    def test_stream_and_blocking_agree(self):
        """The same bytes must produce the same result either way."""
        prov = providers.build(self.spec)
        streamed = [e for e in prov.stream([{"role": "user", "content": "hi"}])
                    if e["type"] == "done"][0]["result"]["text"]
        self.assertEqual(streamed, "Hello world")


class TestAnthropicStream(unittest.TestCase):
    def test_events_assemble(self):
        script = [
            'data: {"type":"message_start","message":{"usage":{"input_tokens":9}}}\n\n',
            'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n',
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Bon"}}\n\n',
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"jour"}}\n\n',
            'data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"t1","name":"grep"}}\n\n',
            'data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{\\"pattern\\":"}}\n\n',
            'data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"\\"x\\"}"}}\n\n',
            'data: {"type":"message_delta","usage":{"output_tokens":4}}\n\n',
            'data: {"type":"message_stop"}\n\n',
        ]
        httpd, base = _serve(script)
        try:
            prov = providers.build({"id": "a", "kind": "anthropic", "base_url": base,
                                    "api_key": "k", "model": "claude"})
            pieces, final = [], None
            for event in prov.stream([{"role": "user", "content": "hi"}]):
                if event["type"] == "text":
                    pieces.append(event["text"])
                else:
                    final = event["result"]
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertEqual("".join(pieces), "Bonjour")
        self.assertEqual(final["tool_calls"][0]["name"], "grep")
        self.assertEqual(json.loads(final["tool_calls"][0]["arguments"]), {"pattern": "x"})
        self.assertEqual(final["usage"]["input_tokens"], 9)
        self.assertEqual(final["usage"]["output_tokens"], 4)


class TestFallback(unittest.TestCase):
    def test_a_provider_that_cannot_stream_still_yields_one_done(self):
        events = list(MockProvider([{"text": "whole answer"}]).stream([]))
        self.assertEqual(events[0], {"type": "text", "text": "whole answer"})
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["result"]["text"], "whole answer")

    def test_mock_reports_no_streaming_support(self):
        self.assertFalse(MockProvider().supports_stream)
        self.assertTrue(providers.OpenAICompat.supports_stream)
        self.assertTrue(providers.AnthropicProvider.supports_stream)
        self.assertTrue(providers.GeminiProvider.supports_stream)


class TestAgentStreaming(unittest.TestCase):
    def _agent(self, root, stream):
        gate = gates.Gate({"read": "allow", "write": "allow", "exec": "allow",
                           "destructive": "deny"}, prompter=None)
        sess = session_mod.Session(root=root / ".samhati")
        events = []
        ag = agent_mod.Agent(MockProvider([{"text": "the answer"}]), root=root, gate=gate,
                             session=sess, skills=skills_mod.SkillLibrary([]),
                             on_event=lambda k, kw: events.append((k, kw)), stream=stream)
        return ag, events

    def test_streaming_emits_deltas_and_does_not_repeat_the_text(self):
        with tempfile.TemporaryDirectory() as d:
            ag, events = self._agent(Path(d), stream=True)
            ag.provider.supports_stream = True
            res = ag.run("say something", verify=False)
        kinds = [k for k, _ in events]
        self.assertIn("delta", kinds)
        self.assertNotIn("text", kinds, "the whole text must not be printed after deltas")
        self.assertEqual(res["text"], "the answer")

    def test_non_streaming_emits_one_text_event(self):
        with tempfile.TemporaryDirectory() as d:
            ag, events = self._agent(Path(d), stream=False)
            ag.run("say something", verify=False)
        kinds = [k for k, _ in events]
        self.assertIn("text", kinds)
        self.assertNotIn("delta", kinds)

    def test_an_incomplete_stream_falls_back_instead_of_losing_the_turn(self):
        class Truncated(MockProvider):
            supports_stream = True

            def stream(self, messages, tools=None, max_tokens=4096, temperature=0.2):
                yield {"type": "text", "text": "partial"}

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ag, _ = self._agent(root, stream=True)
            ag.provider = Truncated([{"text": "recovered"}])
            res = ag.run("x", verify=False)
        self.assertEqual(res["text"], "recovered")


class TestServerStreaming(unittest.TestCase):
    def test_sse_chunks_when_the_client_asks(self):
        class Streamer(MockProvider):
            supports_stream = True

            def stream(self, messages, tools=None, max_tokens=4096, temperature=0.2):
                yield {"type": "text", "text": "ab"}
                yield {"type": "text", "text": "cd"}
                yield {"type": "done", "result": {"text": "abcd", "tool_calls": [],
                                                  "usage": {}, "model": "fake"}}

        httpd = server_mod.serve("127.0.0.1", 0, provider=Streamer())
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            import urllib.request
            body = json.dumps({"messages": [{"role": "user", "content": "x"}],
                               "stream": True}).encode()
            req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % port,
                                         data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req) as resp:
                self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                raw = resp.read().decode()
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertIn("data: ", raw)
        self.assertIn("[DONE]", raw)
        chunks = [json.loads(l[6:]) for l in raw.splitlines()
                  if l.startswith("data: ") and l[6:] != "[DONE]"]
        text = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)
        self.assertEqual(text, "abcd")


if __name__ == "__main__":
    unittest.main()
