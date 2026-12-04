"""The LSP client, against a real server process speaking the real framing."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from samhati import lsp
from tests.fake_lsp import write_server


def start_fake(root: Path):
    """A stub server, launched exactly as a real one would be."""
    script = write_server(root / "fake_server.py")
    return [sys.executable, str(script)]


class TestFraming(unittest.TestCase):
    def test_windows_uris_keep_the_drive_letter(self):
        """file:///C:/x is three slashes; file://C:/x parses C: as a host and loses it."""
        cases = [
            ("file:///C:/Users/x/a.py", "C:/Users/x/a.py"),
            ("file://C:/Users/x/a.py", "C:/Users/x/a.py"),
            ("file://localhost/C:/x/a.py", "C:/x/a.py"),
        ]
        for uri, expected in cases:
            got = lsp.uri_to_path(uri).as_posix()
            self.assertEqual(got.lstrip("/"), expected, uri)

    def test_uri_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a b" / "c.py"
            path.parent.mkdir()
            path.write_text("x = 1\n")
            uri = lsp.path_to_uri(path)
            self.assertTrue(uri.startswith("file://"))
            self.assertNotIn(" ", uri, "a space must be percent-encoded")
            self.assertEqual(lsp.uri_to_path(uri), path.resolve())

    def test_an_unknown_language_has_no_server(self):
        self.assertIsNone(lsp.server_for("cobol"))

    def test_server_for_returns_a_command_and_a_language_id(self):
        found = lsp.server_for("python")
        if found is None:
            self.skipTest("no python language server installed here")
        command, lang_id = found
        self.assertIsInstance(command, list)
        self.assertEqual(lang_id, "python")

    def test_installed_shape(self):
        table = lsp.installed()
        self.assertIn("python", table)
        self.assertIn("rust", table)


class TestClient(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.file = self.root / "a.py"
        self.file.write_text("def f():\n    return 1\n\nx = undefined\n")
        self.client = lsp.Client(self.root, start_fake(self.root), "python", timeout=15)
        self.client.start()

    def tearDown(self):
        self.client.stop()
        self.tmp.cleanup()

    def test_initialize_handshake(self):
        # start() already ran initialize; a second client proves it returns capabilities
        other = lsp.Client(self.root, start_fake(self.root), "python", timeout=15)
        try:
            result = other.start()
            self.assertIn("capabilities", result)
        finally:
            other.stop()

    def test_definition_is_one_based_in_the_result(self):
        locations = self.client.definition(self.file, 0, 0)
        self.assertEqual(len(locations), 1)
        self.assertEqual(locations[0]["line"], 10, "LSP is 0-based; the result must be 1-based")
        self.assertEqual(locations[0]["file"], self.file.resolve())

    def test_references_returns_every_site(self):
        locations = self.client.references(self.file, 0, 0)
        self.assertEqual([l["line"] for l in locations], [2, 6])

    def test_diagnostics_arrive_by_notification(self):
        diagnostics = self.client.diagnostics(self.file, wait=10)
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]["severity"], 1)
        self.assertIn("undefined", diagnostics[0]["message"])

    def test_a_notification_between_requests_does_not_confuse_the_client(self):
        self.client.definition(self.file, 0, 0)
        diagnostics = self.client.diagnostics(self.file, wait=10)
        self.assertTrue(diagnostics)


class TestQuery(unittest.TestCase):
    def test_unknown_language_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.cobol").write_text("x")
            result = lsp.query(root, root / "a.cobol", "definition")
        self.assertFalse(result["ok"])
        self.assertIn("no language", result["error"])

    def test_no_server_is_reported_with_a_fix(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.py").write_text("x = 1\n")
            with mock.patch.object(lsp, "server_for", return_value=None):
                result = lsp.query(root, root / "a.py", "definition")
        self.assertFalse(result["ok"])
        self.assertIn("no language server", result["error"])
        self.assertIn("fix", result)

    def test_a_full_query_against_the_fake_server(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            target = root / "a.py"
            target.write_text("x = 1\n")
            command = start_fake(root)
            with mock.patch.object(lsp, "server_for", return_value=(command, "python")):
                result = lsp.query(root, target, "definition", line=1, col=1)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["locations"][0]["line"], 10)

    def test_render_is_readable(self):
        text = lsp.render({"ok": True, "lang": "python", "server": "pyright-langserver",
                           "locations": [{"file": "/a.py", "line": 3, "col": 1}]})
        self.assertIn("1 location(s)", text)
        self.assertIn("/a.py:3:1", text)

    def test_an_empty_result_does_not_claim_the_code_is_clean(self):
        text = lsp.render({"ok": True, "lang": "python", "server": "pylsp",
                           "diagnostics": []})
        self.assertIn("the server reported no diagnostics", text)
        self.assertIn("not a guarantee", text)

    def test_render_explains_absence(self):
        text = lsp.render({"ok": False, "error": "no language server installed for rust",
                           "fix": "sudo apt-get install -y rust-analyzer"})
        self.assertIn("no language server", text)
        self.assertIn("fix:", text)


class TestAvailable(unittest.TestCase):
    def test_reports_languages_and_servers(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "pyproject.toml").write_text("[project]\nname='x'\n")
            (root / "a.py").write_text("x = 1\n")
            result = lsp.available_for(root)
        self.assertIn("python", result["languages"])
        self.assertIn("python", result["servers"])
        self.assertIsInstance(result["any"], bool)


if __name__ == "__main__":
    unittest.main()
