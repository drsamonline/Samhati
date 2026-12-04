"""MCP over stdio, and the OpenAI-compatible server."""
import io
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from samhati import mcp as mcp_mod, server as server_mod
from samhati.providers import MockProvider


def server_for(root):
    s = mcp_mod.McpServer(root=root, out=io.StringIO())
    return s


class TestMcp(unittest.TestCase):
    def test_initialize_advertises_capabilities(self):
        with tempfile.TemporaryDirectory() as d:
            s = server_for(Path(d))
            r = s.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-06-18"}})
            self.assertEqual(r["result"]["serverInfo"]["name"], "samhati")
            for cap in ("tools", "resources", "prompts"):
                self.assertIn(cap, r["result"]["capabilities"])

    def test_tools_list_includes_the_surface(self):
        with tempfile.TemporaryDirectory() as d:
            s = server_for(Path(d))
            r = s.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = {t["name"] for t in r["result"]["tools"]}
            for expected in ("read_file", "edit_file", "run_shell", "verify",
                             "samhati_ask", "samhati_risk", "samhati_fleet", "samhati_undo"):
                self.assertIn(expected, names)
            self.assertTrue(all("inputSchema" in t for t in r["result"]["tools"]))

    def test_tools_call_reads_a_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.txt").write_text("payload")
            s = server_for(root)
            r = s.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "read_file", "arguments": {"path": "a.txt"}}})
            self.assertIn("payload", r["result"]["content"][0]["text"])
            self.assertFalse(r["result"]["isError"])

    def test_exec_is_denied_over_mcp_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            s = server_for(Path(d))
            r = s.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                          "params": {"name": "run_shell", "arguments": {"command": "ls"}}})
            self.assertIn("DENIED", r["result"]["content"][0]["text"])

    def test_risk_tool(self):
        with tempfile.TemporaryDirectory() as d:
            s = server_for(Path(d))
            r = s.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                          "params": {"name": "samhati_risk", "arguments": {"command": "rm -rf ~"}}})
            self.assertIn("catastrophic", r["result"]["content"][0]["text"])

    def test_unknown_method(self):
        with tempfile.TemporaryDirectory() as d:
            r = server_for(Path(d)).handle({"jsonrpc": "2.0", "id": 9, "method": "nope"})
            self.assertEqual(r["error"]["code"], -32601)

    def test_stdio_transport_writes_one_line_per_message(self):
        with tempfile.TemporaryDirectory() as d:
            out = io.StringIO()
            s = mcp_mod.McpServer(root=Path(d), out=out)
            stdin = io.StringIO(
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
                + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
                + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n")
            s.serve(stdin)
            lines = [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]
            self.assertEqual(len(lines), 2)
            self.assertEqual(lines[1]["id"], 2)


class TestServer(unittest.TestCase):
    def setUp(self):
        self.httpd = server_mod.serve("127.0.0.1", 0, provider=MockProvider([{"text": "pong"}]))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_health_and_models(self):
        base = "http://127.0.0.1:%d" % self.port
        with urllib.request.urlopen(base + "/health") as r:
            self.assertTrue(json.loads(r.read())["ok"])
        with urllib.request.urlopen(base + "/v1/models") as r:
            self.assertEqual(json.loads(r.read())["object"], "list")

    def test_chat_completions_shape(self):
        body = json.dumps({"messages": [{"role": "user", "content": "ping"}]}).encode()
        req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % self.port,
                                     data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            data = json.loads(r.read())
        self.assertEqual(data["choices"][0]["message"]["content"], "pong")
        self.assertEqual(data["object"], "chat.completion")


if __name__ == "__main__":
    unittest.main()
