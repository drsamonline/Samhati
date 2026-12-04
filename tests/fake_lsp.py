"""A fake language server, so the LSP client is tested against the real framing.

The protocol is the part that breaks — Content-Length framing, notifications arriving
between responses, 0-based positions. A mock of the parser would test nothing.
"""
import json
import sys
from pathlib import Path

SCRIPT = r'''
import json, os, sys

def read():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        k, _, v = line.partition(b":")
        headers[k.strip().lower()] = v.strip()
    n = int(headers.get(b"content-length", b"0"))
    return json.loads(sys.stdin.buffer.read(n).decode())

def write(payload):
    body = json.dumps(payload).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()

opened = None
while True:
    msg = read()
    if msg is None:
        break
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        write({"jsonrpc": "2.0", "id": mid, "result": {"capabilities": {"definitionProvider": True}}})
    elif method == "initialized":
        pass
    elif method == "textDocument/didOpen":
        opened = msg["params"]["textDocument"]["uri"]
        # a notification before the answer: the client must not confuse the two
        write({"jsonrpc": "2.0", "method": "window/logMessage",
               "params": {"type": 3, "message": "opened"}})
        write({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
               "params": {"uri": opened, "diagnostics": [
                   {"range": {"start": {"line": 3, "character": 4}},
                    "severity": 1, "message": "undefined name 'x'", "code": "F821"}]}})
    elif method == "textDocument/definition":
        write({"jsonrpc": "2.0", "id": mid, "result": {
            "uri": msg["params"]["textDocument"]["uri"],
            "range": {"start": {"line": 9, "character": 0}}}})
    elif method == "textDocument/references":
        write({"jsonrpc": "2.0", "id": mid, "result": [
            {"uri": msg["params"]["textDocument"]["uri"],
             "range": {"start": {"line": 1, "character": 2}}},
            {"uri": msg["params"]["textDocument"]["uri"],
             "range": {"start": {"line": 5, "character": 0}}}]})
    elif method == "shutdown":
        write({"jsonrpc": "2.0", "id": mid, "result": None})
    elif method == "exit":
        break
    elif mid is not None:
        write({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no"}})
'''


def write_server(path: Path, script: str = SCRIPT) -> Path:
    path.write_text(script)
    return path
