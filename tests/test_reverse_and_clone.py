"""Reverse engineering and site capture — against real bytes, not mocks."""
import http.server
import json
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from samhati import reverse, webclone

PAGE = """<!doctype html><html><head><title>Acme Store</title>
<link rel="stylesheet" href="styles.css"></head>
<body><nav><a href="/">Home</a><a href="/shop">Shop</a></nav>
<h1>Acme Store</h1><h2>New arrivals</h2>
<p>Buy things you do not need with money you do not have.</p>
<img src="/img/hero.png" alt="hero">
<button>Buy now</button><form><input name="q"></form>
<script src="app.js"></script></body></html>"""

CSS = """:root { --brand: #0f62fe; --ink: #161616; }
body { font-family: "Inter", system-ui, sans-serif; color: #161616; font-size: 16px; }
h1 { font-size: 2.5rem; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,.2); }
.card { background: #ffffff; border-radius: 12px; margin: 16px; padding: 24px; }
"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        routes = {"/index.html": (PAGE, "text/html"), "/": (PAGE, "text/html"),
                  "/styles.css": (CSS, "text/css"),
                  "/app.js": ("console.log('hi')", "application/javascript"),
                  "/robots.txt": ("User-agent: *\nDisallow: /private\nAllow: /\n", "text/plain")}
        body, ctype = routes.get(self.path, ("", "text/plain"))
        if not body:
            self.send_response(404)
            self.end_headers()
            return
        raw = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TestReverse(unittest.TestCase):
    def test_a_real_binary(self):
        """Parsed on whatever platform this is: ELF on Linux, Mach-O on macOS."""
        import platform
        target = Path("/bin/ls") if platform.system() != "Windows" else None
        if target is None or not target.is_file():
            self.skipTest("no /bin/ls on this platform")
        report = reverse.suspect(target, read_strings=False, run_tools=False)
        expected = ("macho", "macho-fat") if platform.system() == "Darwin" else ("elf",)
        self.assertIn(report["kind"], expected)
        if report.get("bits") is None:
            # A universal binary whose slices we could not cut: acceptable, but it must
            # say so rather than leave a field quietly absent.
            self.assertTrue(any("universal binary" in str(f.value) for f in report["facts"]))
        else:
            self.assertEqual(report["bits"], 64)
            self.assertIn(report["machine"], ("x86-64", "AArch64", "ARM64"))
        self.assertIn("protections", report)
        self.assertTrue(report["sections"])
        self.assertTrue(report["sha256"])
        self.assertGreater(report["entropy"], 0)

    def test_every_fact_has_a_source(self):
        import platform
        target = Path("/bin/ls") if platform.system() != "Windows" else None
        if target is None or not target.is_file():
            self.skipTest("no /bin/ls")
        report = reverse.suspect(target, read_strings=False, run_tools=False)
        self.assertTrue(report["facts"])
        for f in report["facts"]:
            self.assertTrue(f.source, "%s has no source" % f.claim)

    def test_pe_header(self):
        # Minimal but valid: DOS stub, PE signature, COFF header, optional header
        data = bytearray(b"MZ" + b"\x00" * 0x3E)
        struct.pack_into("<I", data, 0x3C, 0x40)
        data += b"PE\x00\x00"
        data += struct.pack("<HHIIIHH", 0x8664, 1, 0, 0, 0, 240, 0x22)
        opt = bytearray(240)
        struct.pack_into("<H", opt, 0, 0x20B)      # PE32+
        struct.pack_into("<H", opt, 68, 3)         # console
        struct.pack_into("<H", opt, 70, 0x0140)    # ASLR | DEP
        data += opt
        data += b".text\x00\x00\x00" + struct.pack("<IIII", 0x100, 0x1000, 0x100, 0x400)
        data += b"\x00" * 16 + struct.pack("<I", 0x60000020)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sample.exe"
            p.write_bytes(bytes(data))
            report = reverse.suspect(p, read_strings=False, run_tools=False)
        self.assertEqual(report["kind"], "pe")
        self.assertEqual(report["machine"], "x86-64")
        self.assertEqual(report["subsystem"], "console")
        self.assertTrue(report["protections"]["aslr"])
        self.assertTrue(report["protections"]["dep"])

    def test_universal_macho_is_parsed_not_ignored(self):
        """Regression: 'macho-fat' was absent from the parser dispatch, so a universal
        binary was reported as an unrecognised format and never parsed."""
        import struct
        thin = struct.pack(">IIIIII", 0xFEEDFACF, 0x01000007, 3, 2, 0, 0x200000) + b"\x00" * 16
        fat = struct.pack(">II", 0xCAFEBABE, 1) + struct.pack(
            ">IIIII", 0x01000007, 3, 4096, len(thin), 12)
        fat = fat.ljust(4096, b"\x00") + thin
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "universal"
            p.write_bytes(fat)
            report = reverse.suspect(p, read_strings=False, run_tools=False)
        self.assertEqual(report["kind"], "macho-fat")
        self.assertEqual(report["slices"], 1)
        self.assertEqual(report["bits"], 64)
        self.assertEqual(report["machine"], "x86-64")

    def test_macho_sections_are_parsed(self):
        """Sections are the only way to see per-section entropy on macOS."""
        import struct
        segname = b"__TEXT".ljust(16, b"\x00")

        def sect(name, addr, size, offset):
            return (name.ljust(16, b"\x00") + segname + struct.pack("<QQ", addr, size)
                    + struct.pack("<I", offset) + struct.pack("<IIIIIII", 0, 0, 0, 0, 0, 0, 0))

        sects = sect(b"__text", 0x1000, 64, 0x200) + sect(b"__cstring", 0x1040, 32, 0x240)
        seg = (struct.pack("<II", 0x19, 72 + len(sects)) + segname
               + struct.pack("<QQQQ", 0, 0x2000, 0, 0x400)
               + struct.pack("<IIII", 7, 5, 2, 0) + sects)
        header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x01000007, 3, 2, 1, len(seg),
                             0x200000, 0)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m"
            p.write_bytes(header + seg + b"\x00" * 64)
            report = reverse.suspect(p, read_strings=False, run_tools=False)
        names = [s["name"] for s in report["sections"]]
        self.assertIn("__TEXT.__text", names)
        self.assertIn("__TEXT.__cstring", names)

    def test_macho_header(self):
        data = struct.pack(">IIIIIII", 0xFEEDFACF, 0x01000007, 3, 2, 0, 0, 0x200000) + b"\x00" * 16
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sample.macho"
            p.write_bytes(data)
            report = reverse.suspect(p, read_strings=False, run_tools=False)
        self.assertEqual(report["kind"], "macho")
        self.assertEqual(report["machine"], "x86-64")
        self.assertTrue(report["protections"]["pie"])

    def test_unknown_file_is_reported_not_crashed(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "notes.txt"
            p.write_text("just some text, not an executable")
            report = reverse.suspect(p, read_strings=True, run_tools=False)
        self.assertEqual(report["kind"], "unknown")
        self.assertTrue(report["warnings"])

    def test_missing_file(self):
        report = reverse.suspect(Path("/nonexistent/xyz"))
        self.assertIn("error", report)

    def test_entropy(self):
        self.assertLess(reverse.entropy(b"\x00" * 4096), 0.1)
        self.assertGreater(reverse.entropy(bytes(range(256)) * 16), 7.5)

    def test_high_entropy_warns(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "packed.bin"
            p.write_bytes(bytes((i * 37 + 11) % 256 for i in range(20000)))
            report = reverse.suspect(p, read_strings=False, run_tools=False)
        self.assertTrue(any("entropy" in w for w in report["warnings"]))

    def test_strings_and_interesting(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.bin"
            p.write_bytes(b"\x00" * 64 + b"https://example.com/api\x00password=hunter2\x00")
            report = reverse.suspect(p, read_strings=True, run_tools=False)
        self.assertIn("https://example.com/api", report["interesting"])
        self.assertTrue(any("password" in s for s in report["interesting"]))

    def test_fingerprint_go(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "app.bin"
            p.write_bytes(b"\x00" * 100 + b"Go build ID: \"abc\"\x00")
            report = reverse.suspect(p, read_strings=False, run_tools=False)
        self.assertIn("go", report["fingerprints"])

    def test_render_and_save(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "f.bin"
            p.write_bytes(b"MZ" + b"\x00" * 200)
            report = reverse.suspect(p, read_strings=False, run_tools=False)
            md = reverse.render_md(report)
            self.assertIn("Suspect report", md)
            self.assertIn("## Evidence", md)
            self.assertIn("does not unpack", md)
            paths = reverse.save(report, Path(d) / "out")
            self.assertTrue(paths["markdown"].is_file())
            data = json.loads(paths["json"].read_text())
            self.assertEqual(data["kind"], "pe")

    def test_tool_inventory(self):
        avail = reverse.available_tools()
        self.assertIn("readelf", avail)
        self.assertIn("objdump", avail)


class TestWebClone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        cls.base = "http://127.0.0.1:%d" % cls.port
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_capture_inlines_css_and_js(self):
        cap = webclone.capture(self.base + "/index.html", allow_local=True)
        self.assertEqual(cap.status, 200)
        self.assertEqual(cap.title, "Acme Store")
        self.assertGreaterEqual(len(cap.assets), 2)
        self.assertIn("--brand", cap.css())

    def test_tokens(self):
        cap = webclone.capture(self.base + "/index.html", allow_local=True)
        tokens = webclone.extract_tokens(cap.css())
        self.assertIn("#0f62fe", tokens["colors"])
        self.assertIn("Inter", tokens["fonts"])
        self.assertIn("brand", tokens["css_variables"])
        self.assertTrue(tokens["radii"])

    def test_write_site(self):
        cap = webclone.capture(self.base + "/index.html", allow_local=True)
        with tempfile.TemporaryDirectory() as d:
            result = webclone.write_site(cap, Path(d) / "site")
            html = result["index"].read_text()
            self.assertIn("<style>", html)
            self.assertIn("--brand", html)
            self.assertIn("<script>", html)
            self.assertNotIn('href="styles.css"', html)
            self.assertIn("# DESIGN.md", result["design"].read_text())
            self.assertIn("summary", result["manifest"].read_text())

    def test_fidelity_identical_is_close(self):
        cap = webclone.capture(self.base + "/index.html", allow_local=True)
        result = webclone.fidelity(cap, PAGE, CSS)
        self.assertGreater(result["score"], 95)
        self.assertEqual(result["verdict"], "close")

    def test_fidelity_different_is_low(self):
        cap = webclone.capture(self.base + "/index.html", allow_local=True)
        other = "<html><head><title>Other</title></head><body><h1>Different</h1></body></html>"
        result = webclone.fidelity(cap, other, "")
        self.assertLess(result["score"], 60)
        self.assertIn(result["verdict"], ("different", "recognisable"))
        self.assertIn("visible text", result["weakest"])

    def test_fidelity_reports_every_signal(self):
        cap = webclone.capture(self.base + "/index.html", allow_local=True)
        result = webclone.fidelity(cap, PAGE, CSS)
        names = {s["signal"] for s in result["signals"]}
        for expected in ("title", "headings", "visible text", "palette", "type", "images"):
            self.assertIn(expected, names)

    def test_private_address_guard(self):
        with self.assertRaises(ValueError):
            webclone.fetch("http://127.0.0.1:9/x")
        with self.assertRaises(ValueError):
            webclone.fetch("file:///etc/passwd")

    def test_robots_disallow_is_honoured(self):
        ok, why = webclone.robots_allows(self.base + "/private/page", allow_local=True)
        self.assertFalse(ok, why)
        ok, why = webclone.robots_allows(self.base + "/index.html", allow_local=True)
        self.assertTrue(ok, why)

    def test_robots_blocks_capture(self):
        with self.assertRaises(PermissionError):
            webclone.capture(self.base + "/private/x", allow_local=True)

    def test_404_is_reported(self):
        cap = webclone.capture(self.base + "/nope", allow_local=True)
        self.assertEqual(cap.status, 404)


if __name__ == "__main__":
    unittest.main()
