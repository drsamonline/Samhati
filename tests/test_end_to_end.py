"""End to end, out of the box: a fake OpenAI-compatible endpoint, no real key.

This is the "does it actually work" test. It starts a server that speaks the OpenAI
wire format, points Samhati at it with the same two environment variables any other
tool would use, and runs a real task: write a file, then verify it with the project's
own test command.
"""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

PACKAGE_JSON = json.dumps({"name": "fixture", "version": "1.0.0",
                           "scripts": {"test": "python3 -c \"print(1)\""}})


SCRIPT = [
    {"tool_calls": [{"id": "c1", "type": "function",
                     "function": {"name": "write_file",
                                  "arguments": json.dumps({"path": "hello.py",
                                                           "content": "print('hi')\n"})}}]},
    {"content": "Created hello.py and the project's tests pass."},
]


class FakeOpenAI(BaseHTTPRequestHandler):
    state = {"i": 0}

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        assert body.get("messages"), "no messages sent"
        step = SCRIPT[min(FakeOpenAI.state["i"], len(SCRIPT) - 1)]
        FakeOpenAI.state["i"] += 1
        msg = {"role": "assistant", "content": step.get("content")}
        if step.get("tool_calls"):
            msg["tool_calls"] = step["tool_calls"]
        out = json.dumps({"id": "x", "object": "chat.completion", "model": "fake",
                          "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                          "usage": {"total_tokens": 1}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class TestOutOfTheBox(unittest.TestCase):
    def test_run_with_only_environment_variables(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "package.json").write_text(PACKAGE_JSON)
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAI)
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                env = {
                    "OPENAI_BASE_URL": "http://127.0.0.1:%d/v1" % port,
                    "OPENAI_API_KEY": "test",
                    "SAMHATI_HOME": str(root / ".home"),
                }
                with mock.patch.dict(os.environ, env, clear=False):
                    old = os.getcwd()
                    os.chdir(root)
                    try:
                        from samhati import cli
                        code = cli.main(["run", "create hello.py", "--yes", "--json"])
                    finally:
                        os.chdir(old)
                self.assertEqual(code, 0)
                self.assertTrue((root / "hello.py").is_file())
                self.assertEqual((root / "hello.py").read_text(), "print('hi')\n")
                runs = (root / ".samhati" / "runs.jsonl").read_text().strip().splitlines()
                record = json.loads(runs[-1])
                self.assertEqual(record["status"], "done")
                self.assertTrue(record["verified"])
                self.assertEqual(record["writes"], 1)
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
