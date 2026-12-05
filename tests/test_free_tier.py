"""What actually breaks on a free tier: rate limits and models without function calling."""
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from samhati import providers


class Handler(BaseHTTPRequestHandler):
    """A provider that rejects `tools`, or rate-limits, depending on the path."""
    mode = "no-tools"
    hits = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        Handler.hits.append({"tools": "tools" in body,
                             "system": (body.get("messages") or [{}])[0].get("content", "")})
        if Handler.mode == "rate-limited" and len(Handler.hits) == 1:
            payload = b'{"error": "slow down"}'
            self.send_response(429)
            self.send_header("Retry-After", "3")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if Handler.mode == "no-tools" and "tools" in body:
            payload = b'{"error": {"message": "tools are not supported by this model"}}'
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        content = ('```json\n{"tool": "read_file", "args": {"path": "a.py"}}\n```'
                   if Handler.mode == "no-tools" else "plain answer")
        payload = json.dumps({"choices": [{"message": {"content": content}}],
                              "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                              "model": "free-model"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class ServerCase(unittest.TestCase):
    mode = "no-tools"

    def setUp(self):
        Handler.hits = []
        Handler.mode = self.mode
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/v1" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def provider(self):
        return providers.OpenAICompat({"id": "free", "kind": "openai", "base_url": self.url,
                                       "api_key": "x", "model": "free-model"})

    def tools(self):
        return [{"type": "function", "function": {
            "name": "read_file", "description": "Read a file.",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]


class TestNoFunctionCalling(ServerCase):
    mode = "no-tools"

    def test_a_route_without_tools_still_calls_one(self):
        result = self.provider().chat([{"role": "system", "content": "be helpful"},
                                       {"role": "user", "content": "read a.py"}],
                                      tools=self.tools())
        self.assertEqual(len(result["tool_calls"]), 1)
        self.assertEqual(result["tool_calls"][0]["name"], "read_file")
        self.assertEqual(json.loads(result["tool_calls"][0]["arguments"]), {"path": "a.py"})

    def test_the_protocol_reaches_the_system_prompt(self):
        self.provider().chat([{"role": "system", "content": "be helpful"},
                              {"role": "user", "content": "x"}], tools=self.tools())
        system = Handler.hits[-1]["system"]
        self.assertIn("no function calling", system)
        self.assertIn("read_file", system)

    def test_the_json_block_is_not_left_in_the_reply(self):
        result = self.provider().chat([{"role": "system", "content": "s"},
                                       {"role": "user", "content": "x"}], tools=self.tools())
        self.assertNotIn("```", result["text"])

    def test_it_remembers_and_skips_the_failing_attempt(self):
        provider = self.provider()
        for _ in range(3):
            provider.chat([{"role": "system", "content": "s"},
                           {"role": "user", "content": "x"}], tools=self.tools())
        self.assertTrue(provider.tools_unsupported)
        sent_with_tools = [h for h in Handler.hits if h["tools"]]
        self.assertEqual(len(sent_with_tools), 1, "it kept trying tools after being refused")


class TestRateLimit(ServerCase):
    mode = "rate-limited"

    def test_retry_after_is_honoured(self):
        slept = []
        with mock.patch.object(providers.time, "sleep", side_effect=slept.append):
            result = self.provider().chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result["text"], "plain answer")
        self.assertEqual(slept, [3.0], "the server said 3 seconds; we must wait 3")

    def test_a_429_without_a_header_still_backs_off_long_enough(self):
        error = providers.ProviderError("rate limited", status=429, retryable=True)
        self.assertEqual(self.provider()._wait(error, 0), 2.0)
        self.assertEqual(self.provider()._wait(error, 1), 8.0)
        self.assertEqual(self.provider()._wait(error, 2), 20.0)

    def test_a_server_answer_wins_over_the_backoff(self):
        error = providers.ProviderError("slow", status=429, retryable=True, retry_after=45)
        self.assertEqual(self.provider()._wait(error, 0), 45.0)

    def test_an_absurd_retry_after_is_capped(self):
        error = providers.ProviderError("slow", status=429, retryable=True,
                                        retry_after=3600)
        self.assertEqual(self.provider()._wait(error, 0), 120.0)


class TestProtocol(unittest.TestCase):
    def test_a_fenced_block_is_parsed(self):
        calls, rest = providers.parse_tool_calls(
            'Let me look.\n```json\n{"tool": "grep", "args": {"pattern": "x"}}\n```')
        self.assertEqual(calls[0]["name"], "grep")
        self.assertEqual(rest, "Let me look.")

    def test_a_bare_object_is_parsed(self):
        calls, _ = providers.parse_tool_calls('{"tool": "glob", "args": {"pattern": "*"}}')
        self.assertEqual(calls[0]["name"], "glob")

    def test_a_bare_array_is_parsed(self):
        calls, _ = providers.parse_tool_calls(
            '[{"tool": "a", "args": {}}, {"tool": "b", "args": {}}]')
        self.assertEqual([c["name"] for c in calls], ["a", "b"])

    def test_plain_prose_yields_nothing(self):
        calls, rest = providers.parse_tool_calls("I have finished the task.")
        self.assertEqual(calls, [])
        self.assertEqual(rest, "I have finished the task.")

    def test_broken_json_is_not_a_crash(self):
        calls, _ = providers.parse_tool_calls('```json\n{"tool": oops}\n```')
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
