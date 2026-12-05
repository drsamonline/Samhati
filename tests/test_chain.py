"""A free route that rate-limits must not end the run — and nothing unlisted is tried."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from samhati import providers


class Mode:
    def __init__(self, fail_first=0, status=429):
        self.fail_first = fail_first
        self.status = status
        self.hits = 0


class Handler(BaseHTTPRequestHandler):
    """Each server gets its own subclass, so two servers cannot share one counter."""

    def log_message(self, *a):
        pass

    def do_POST(self):
        mode = type(self).mode
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        mode.hits += 1
        if mode.hits <= mode.fail_first:
            payload = b'{"error": "nope"}'
            self.send_response(mode.status)
            self.send_header("Retry-After", "0")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        payload = json.dumps({"choices": [{"message": {"content": "answered"}}],
                              "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                              "model": "m"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def serve(mode):
    handler = type("H%d" % id(mode), (Handler,), {"mode": mode})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, "http://127.0.0.1:%d/v1" % server.server_address[1]


def provider(url, name):
    return providers.OpenAICompat({"id": name, "kind": "openai", "base_url": url,
                                    "api_key": "x", "model": name})


class TestChain(unittest.TestCase):
    def test_the_first_route_answers_when_it_can(self):
        first = Mode()
        server, url = serve(first)
        try:
            chain = providers.Chain([provider(url, "free"), provider(url, "paid")])
            with mock.patch.object(providers.time, "sleep"):
                result = chain.chat([{"role": "user", "content": "hi"}])
        finally:
            server.shutdown()
        self.assertEqual(result["route"], "free")
        self.assertEqual(chain.current, 0)

    def test_a_rate_limited_free_route_falls_through_to_the_paid_one(self):
        free = Mode(fail_first=99)
        paid = Mode()
        server_a, url_a = serve(free)
        server_b, url_b = serve(paid)
        try:
            chain = providers.Chain([provider(url_a, "free"), provider(url_b, "paid")])
            with mock.patch.object(providers.time, "sleep"):
                result = chain.chat([{"role": "user", "content": "hi"}])
        finally:
            server_a.shutdown()
            server_b.shutdown()
        self.assertEqual(result["route"], "paid")
        self.assertEqual(result["text"], "answered")

    def test_the_switch_is_sticky(self):
        free = Mode(fail_first=99)
        paid = Mode()
        server_a, url_a = serve(free)
        server_b, url_b = serve(paid)
        try:
            chain = providers.Chain([provider(url_a, "free"), provider(url_b, "paid")])
            with mock.patch.object(providers.time, "sleep"):
                chain.chat([{"role": "user", "content": "one"}])
                before = free.hits
                chain.chat([{"role": "user", "content": "two"}])
        finally:
            server_a.shutdown()
            server_b.shutdown()
        self.assertEqual(chain.current, 1)
        self.assertEqual(free.hits, before, "it re-probed the resting free route")

    def test_a_switch_is_announced(self):
        free = Mode(fail_first=99)
        paid = Mode()
        server_a, url_a = serve(free)
        server_b, url_b = serve(paid)
        seen = []
        try:
            chain = providers.Chain([provider(url_a, "free"), provider(url_b, "paid")],
                                    on_switch=lambda a, b: seen.append((a, b)))
            with mock.patch.object(providers.time, "sleep"):
                chain.chat([{"role": "user", "content": "hi"}])
        finally:
            server_a.shutdown()
            server_b.shutdown()
        self.assertEqual(seen, [("free", "paid")])

    def test_every_route_failing_is_an_error_not_a_hang(self):
        free = Mode(fail_first=99)
        server, url = serve(free)
        try:
            chain = providers.Chain([provider(url, "only")])
            with mock.patch.object(providers.time, "sleep"):
                with self.assertRaises(providers.ProviderError):
                    chain.chat([{"role": "user", "content": "hi"}])
        finally:
            server.shutdown()

    def test_an_empty_chain_is_refused(self):
        with self.assertRaises(providers.ProviderError):
            providers.Chain([])

    def test_only_listed_routes_are_ever_tried(self):
        """The user's list is the whole budget of trust."""
        free = Mode(fail_first=99)
        server, url = serve(free)
        try:
            chain = providers.Chain([provider(url, "listed")])
            with mock.patch.object(providers.time, "sleep"):
                with self.assertRaises(providers.ProviderError):
                    chain.chat([{"role": "user", "content": "hi"}])
        finally:
            server.shutdown()
        self.assertEqual({t["route"] for t in chain.tried}, {"listed"})


if __name__ == "__main__":
    unittest.main()
