"""A language server client, so "where is this defined" is answered by a compiler.

A regex import graph knows that `app/core.py` exists. It does not know that `f` in
`app/api.py` line 12 is `app.core.f`, that three call sites in two other modules depend on
it, or that the type on line 40 does not match. A language server does.

This speaks LSP over stdio to whatever server is installed and does nothing clever when
none is: the absence is reported with the install command, not hidden behind an empty
result.

The servers are not bundled. They are large, they are per-language, and a coding agent
should use the one your editor already uses.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, unquote, urlparse

DEFAULT_TIMEOUT = 20.0

# language id -> (server command, language id LSP expects)
SERVERS: Dict[str, List[Tuple[List[str], str]]] = {
    "python": [(["pyright-langserver", "--stdio"], "python"),
               (["pylsp"], "python"),
               (["basedpyright-langserver", "--stdio"], "python")],
    "typescript": [(["typescript-language-server", "--stdio"], "typescript"),
                   (["vscode-typescript-language-server", "--stdio"], "typescript")],
    "javascript": [(["typescript-language-server", "--stdio"], "javascript")],
    "rust": [(["rust-analyzer"], "rust")],
    "go": [(["gopls"], "go")],
    "c": [(["clangd"], "c")],
    "cpp": [(["clangd"], "cpp")],
    "java": [(["jdtls"], "java")],
    "lua": [(["lua-language-server"], "lua")],
    "php": [(["intelephense", "--stdio"], "php")],
    "ruby": [(["solargraph", "stdio"], "ruby")],
    "swift": [(["sourcekit-lsp"], "swift")],
    "dart": [([ "dart", "language-server"], "dart")],
    "elixir": [(["elixir-ls"], "elixir")],
    "haskell": [(["haskell-language-server-wrapper", "--lsp"], "haskell")],
    "zig": [(["zls"], "zig")],
}


class LspError(RuntimeError):
    pass


def server_for(lang_id: str) -> Optional[Tuple[List[str], str]]:
    """The first server for this language whose binary is on PATH."""
    import shutil
    for command, lsp_id in SERVERS.get(lang_id, []):
        if shutil.which(command[0]):
            return command, lsp_id
    return None


def installed() -> Dict[str, Optional[str]]:
    out: Dict[str, Optional[str]] = {}
    for lang_id in SERVERS:
        found = server_for(lang_id)
        out[lang_id] = found[0][0] if found else None
    return out


DRIVE = __import__("re").compile(r"^/([A-Za-z]:)")


def path_to_uri(path: Path) -> str:
    """A file URI. Windows needs three slashes: file:///C:/x, not file://C:/x —
    the two-slash form parses C: as a host and loses the drive."""
    p = Path(path).resolve()
    posix = p.as_posix()
    if posix.startswith("/"):
        return "file://" + quote(posix, safe="/:")
    return "file:///" + quote(posix, safe="/:")


def uri_to_path(uri: str) -> Path:
    parsed = urlparse(uri)
    path = unquote(parsed.path or "")
    if parsed.netloc and parsed.netloc not in ("", "localhost"):
        path = "/%s%s" % (parsed.netloc, path)
    match = DRIVE.match(path)
    if match:                       # /C:/Users/x -> C:/Users/x
        path = path[1:]
    return Path(path)


class Client:
    """One server process, one file at a time. Deliberately synchronous."""

    def __init__(self, root: Path, command: List[str], lang_id: str,
                 timeout: float = DEFAULT_TIMEOUT):
        self.root = Path(root).resolve()
        self.command = command
        self.lang_id = lang_id
        self.timeout = timeout
        self.proc: Optional[subprocess.Popen] = None
        self._id = 0
        self._diagnostics: Dict[str, List[dict]] = {}
        self._diagnostic_events = 0
        self._lock = threading.Lock()
        self._queue: "queue.Queue[Optional[dict]]" = queue.Queue()
        self._reader: Optional[threading.Thread] = None
        self._stderr: List[str] = []
        self.log: List[str] = []

    # -- transport -------------------------------------------------------
    def _write(self, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        self.proc.stdin.flush()

    def _read_message(self) -> Optional[dict]:
        assert self.proc and self.proc.stdout
        headers = {}
        while True:
            line = self.proc.stdout.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                break
            if b":" in line:
                key, _, value = line.partition(b":")
                headers[key.strip().lower()] = value.strip()
        try:
            length = int(headers.get(b"content-length", b"0"))
        except ValueError:
            return None
        if length <= 0:
            return None
        body = self.proc.stdout.read(length)
        if not body:
            return None
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            return None

    def _read_loop(self) -> None:
        """One thread owns stdout. Without this, a server that goes quiet blocks the
        caller in readline and every timeout in the client is decoration."""
        while True:
            try:
                message = self._read_message()
            except Exception:                              # noqa: BLE001
                message = None
            self._queue.put(message)
            if message is None:
                return

    def _next(self, deadline: float) -> Optional[dict]:
        remaining = deadline - time.time()
        if remaining <= 0:
            return None
        try:
            return self._queue.get(timeout=remaining)
        except queue.Empty:
            return None

    def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for line in self.proc.stderr:
            self._stderr.append(line.decode("utf-8", "replace").rstrip())
            if len(self._stderr) > 200:
                break

    # -- lifecycle -------------------------------------------------------
    def start(self) -> dict:
        try:
            self.proc = subprocess.Popen(
                self.command, cwd=str(self.root), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as e:
            raise LspError("cannot start %s: %s" % (self.command[0], e))
        threading.Thread(target=self._drain_stderr, daemon=True).start()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        result = self.request("initialize", {
            "processId": os.getpid(),
            "rootUri": path_to_uri(self.root),
            "capabilities": {
                "textDocument": {
                    "definition": {"linkSupport": False},
                    "references": {},
                    "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                    "publishDiagnostics": {"relatedInformation": False},
                },
            },
            "workspaceFolders": [{"uri": path_to_uri(self.root), "name": self.root.name}],
        })
        self.notify("initialized", {})
        return result or {}

    def stop(self) -> None:
        if not self.proc:
            return
        try:
            self.request("shutdown", {}, timeout=3)
            self.notify("exit", {})
        except Exception:                                  # noqa: BLE001
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:                                  # noqa: BLE001
            try:
                self.proc.kill()
            except Exception:                              # noqa: BLE001
                pass
        # Close the pipes explicitly: a subprocess whose handles stay open leaks a file
        # descriptor per query, and this client starts a process per query.
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:                              # noqa: BLE001
                pass

    # -- messages --------------------------------------------------------
    def notify(self, method: str, params: dict) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method: str, params: dict, timeout: Optional[float] = None) -> Any:
        with self._lock:
            self._id += 1
            mid = self._id
            self._write({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        deadline = time.time() + (timeout or self.timeout)
        while time.time() < deadline:
            message = self._next(deadline)
            if message is None:
                raise LspError("%s did not answer %s within %.1fs"
                               % (self.command[0], method, timeout or self.timeout))
            if message.get("id") == mid:
                if "error" in message:
                    raise LspError("%s: %s" % (method, message["error"].get("message", "error")))
                return message.get("result")
            self._absorb(message)
        raise LspError("%s did not answer %s within %.1fs"
                       % (self.command[0], method, timeout or self.timeout))

    def _answer_server_request(self, message: dict) -> bool:
        """A server may send a request *to* the client and wait for the reply.

        pylsp asks `window/workDoneProgress/create` and `workspace/configuration` while
        it is analysing. Ignoring those stalls it, and the stall looks exactly like
        "no diagnostics" — which is how this was found.
        """
        if "id" not in message or "method" not in message:
            return False
        method = message["method"]
        if method == "workspace/configuration":
            items = (message.get("params") or {}).get("items") or []
            result: Any = [None for _ in items]
        elif method == "workspace/workspaceFolders":
            result = [{"uri": path_to_uri(self.root), "name": self.root.name}]
        elif method == "client/registerCapability" or method == "window/workDoneProgress/create":
            result = None
        else:
            result = None
        try:
            self._write({"jsonrpc": "2.0", "id": message["id"], "result": result})
        except Exception:                                  # noqa: BLE001
            pass
        return True

    def _absorb(self, message: dict) -> None:
        """Notifications arrive between responses; keep the ones we care about."""
        if self._answer_server_request(message):
            return
        if message.get("method") == "textDocument/publishDiagnostics":
            params = message.get("params") or {}
            self._diagnostics[params.get("uri", "")] = params.get("diagnostics") or []
            self._diagnostic_events += 1

    # -- queries ---------------------------------------------------------
    def open(self, path: Path) -> str:
        uri = path_to_uri(path)
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        self.notify("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": self.lang_id, "version": 1, "text": text}})
        return uri

    def definition(self, path: Path, line: int, col: int) -> List[dict]:
        uri = self.open(path)
        result = self.request("textDocument/definition", {
            "textDocument": {"uri": uri},
            "position": {"line": max(0, line), "character": max(0, col)}})
        return _locations(result)

    def references(self, path: Path, line: int, col: int) -> List[dict]:
        uri = self.open(path)
        result = self.request("textDocument/references", {
            "textDocument": {"uri": uri},
            "position": {"line": max(0, line), "character": max(0, col)},
            "context": {"includeDeclaration": True}})
        return _locations(result)

    def diagnostics(self, path: Path, wait: float = 10.0) -> List[dict]:
        """Open the file and wait for the server's own analysis of it."""
        uri = self.open(path)
        deadline = time.time() + wait
        first_publish: Optional[float] = None
        # A server commonly publishes an empty set first, then the real analysis. Taking
        # the first publish reports "no diagnostics" for a file that has one.
        while time.time() < deadline:
            current = self._diagnostics.get(uri)
            if current:
                return current
            if current is not None:
                if first_publish is None:
                    first_publish = time.time()
                elif time.time() - first_publish > 1.5:
                    return current          # settled on empty: the server found nothing
            message = self._next(deadline)
            if message is None:
                break
            self._absorb(message)
        return self._diagnostics.get(uri, [])


def _locations(result: Any) -> List[dict]:
    if not result:
        return []
    items = result if isinstance(result, list) else [result]
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        target = item.get("targetUri") or item.get("uri") or ""
        span = item.get("targetSelectionRange") or item.get("range") or {}
        start = span.get("start") or {}
        out.append({"file": uri_to_path(target) if target else Path(""),
                    "line": int(start.get("line", 0)) + 1,
                    "col": int(start.get("character", 0)) + 1})
    return out


def available_for(root: Path) -> Dict[str, Any]:
    from . import lang
    detected = lang.detect(Path(root))
    out: Dict[str, Any] = {"languages": detected, "servers": {}}
    for lang_id in detected:
        found = server_for(lang_id)
        out["servers"][lang_id] = found[0][0] if found else None
    out["any"] = any(v for v in out["servers"].values())
    return out


def query(root: Path, path: Path, action: str, line: int = 1, col: int = 1,
          timeout: float = DEFAULT_TIMEOUT, wait: float = 10.0) -> Dict[str, Any]:
    """One query, one server, started and stopped. Returns what was asked for, or why not."""
    from . import lang
    root = Path(root)
    path = Path(path)
    if not path.is_absolute():
        path = root / path
    lang_id = lang.lang_of(path)
    if not lang_id:
        return {"ok": False, "error": "no language for %s" % path.name}
    found = server_for(lang_id)
    if not found:
        from . import preflight
        command, lsp_id = (SERVERS.get(lang_id) or [([], lang_id)])[0]
        fix = preflight._fixes_for(command[0]) if command else []
        return {"ok": False, "lang": lang_id, "error": "no language server installed for %s"
                % lang_id, "fix": fix[0].command if fix else "",
                "hint": "install one and Samhati will use it; nothing else changes"}
    command, lsp_id = found
    client = Client(root, command, lsp_id, timeout=timeout)
    try:
        client.start()
        if action == "definition":
            locations = client.definition(path, line - 1, col - 1)
        elif action == "references":
            locations = client.references(path, line - 1, col - 1)
        elif action == "diagnostics":
            raw = client.diagnostics(path, wait=wait)
            return {"ok": True, "lang": lang_id, "server": command[0],
                    "diagnostics": [{"file": str(path), "line": int(d.get("range", {})
                                     .get("start", {}).get("line", 0)) + 1,
                                     "severity": {1: "error", 2: "warning", 3: "info",
                                                  4: "hint"}.get(d.get("severity"), "error"),
                                     "message": (d.get("message") or "")[:300],
                                     "code": str(d.get("code") or "")}
                                    for d in raw]}
        else:
            return {"ok": False, "error": "unknown action %r" % action}
        return {"ok": True, "lang": lang_id, "server": command[0],
                "locations": [{"file": str(loc["file"]), "line": loc["line"], "col": loc["col"]}
                              for loc in locations]}
    except LspError as e:
        return {"ok": False, "lang": lang_id, "server": command[0], "error": str(e),
                "stderr": "\n".join(client._stderr[-5:])[:400]}
    finally:
        client.stop()


def render(result: Dict[str, Any]) -> str:
    if not result.get("ok"):
        rows = ["language server: %s" % (result.get("error") or "unavailable")]
        if result.get("fix"):
            rows.append("  fix: %s" % result["fix"])
        if result.get("stderr"):
            rows.append("  server stderr: %s" % result["stderr"].splitlines()[-1][:160])
        return "\n".join(rows)
    if "diagnostics" in result:
        items = result["diagnostics"]
        if not items:
            return ("%s (%s): the server reported no diagnostics.\n"
                    "  That is the server's answer, not a guarantee: a language server with "
                    "no lint\n  plugin installed reports an empty set for a file with errors. "
                    "If you expected\n  findings, check the server's own plugins."
                    % (result["lang"], result["server"]))
        rows = ["%s (%s): %d diagnostic(s)" % (result["lang"], result["server"], len(items))]
        for d in items[:20]:
            rows.append("  %s:%d  [%s] %s" % (Path(d["file"]).name, d["line"],
                                              d["severity"], d["message"][:110]))
        return "\n".join(rows)
    locations = result.get("locations") or []
    if not locations:
        return "%s (%s): nothing found at that position" % (result["lang"], result["server"])
    rows = ["%s (%s): %d location(s)" % (result["lang"], result["server"], len(locations))]
    for loc in locations[:20]:
        rows.append("  %s:%d:%d" % (loc["file"], loc["line"], loc["col"]))
    return "\n".join(rows)
