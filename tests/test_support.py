"""The support bundle: complete, and never carrying a credential."""
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from samhati import problems, support

SECRET = "sk-abcdefghijklmnop1234567890"


class TestRedaction(unittest.TestCase):
    def test_a_key_in_config_is_never_printed(self):
        cfg = {"providers": {"openai": {"api_key": SECRET, "base_url": "https://x/v1"}}}
        safe = support.redact(cfg)
        blob = json.dumps(safe)
        self.assertNotIn(SECRET, blob)
        self.assertIn("<set:", blob)
        self.assertIn("https://x/v1", blob, "non-secret values must survive")

    def test_a_token_nested_in_a_list_is_redacted(self):
        safe = support.redact({"items": [{"token": SECRET}]})
        self.assertNotIn(SECRET, json.dumps(safe))

    def test_a_command_with_a_bearer_token_is_masked(self):
        self.assertNotIn(SECRET, support.redact({"note": "curl -H 'Authorization: Bearer " + SECRET + "'"}))

    def test_env_reports_presence_not_value(self):
        os.environ["OPENAI_API_KEY"] = SECRET
        try:
            text = "\n".join(support.env_block())
        finally:
            del os.environ["OPENAI_API_KEY"]
        self.assertNotIn(SECRET, text)
        self.assertIn("set (", text)

    def test_env_reports_unset(self):
        os.environ.pop("GEMINI_API_KEY", None)
        text = "\n".join(support.env_block())
        self.assertIn("`GEMINI_API_KEY` | unset", text)


class TestBundle(unittest.TestCase):
    def _root(self):
        d = tempfile.mkdtemp()
        root = Path(d)
        (root / "samhati.json").write_text(json.dumps(
            {"provider": "openai", "providers": {"openai": {"api_key": SECRET}}}))
        (root / ".samhati").mkdir()
        (root / ".samhati" / "last-run.json").write_text(json.dumps(
            {"task": "add a flag", "status": "done", "steps": 3, "writes": 1, "verified": True,
             "events": [{"kind": "tool", "name": "read_file"}]}))
        return root

    def test_bundle_has_every_section(self):
        text = support.build(self._root())
        for heading in ("## Runtime", "## Environment", "## Checks", "## Configuration",
                        "## Repository", "## Last run", "## Problems recorded",
                        "## What to do with this"):
            self.assertIn(heading, text)

    def test_bundle_never_contains_the_key(self):
        root = self._root()
        text = support.build(root)
        self.assertNotIn(SECRET, text)
        self.assertIn("<set:", text)

    def test_bundle_names_the_issue_url(self):
        self.assertIn(support.ISSUE_URL, support.build(self._root()))

    def test_write_creates_the_file(self):
        root = self._root()
        out = root / "b.md"
        written = support.write(root, out=out)
        self.assertTrue(written["bundle"].is_file())
        self.assertNotIn(SECRET, out.read_text())

    def test_zip_contains_the_machine_readable_files(self):
        root = self._root()
        written = support.write(root, out=root / "b.md", as_zip=True)
        self.assertIn("zip", written)
        with zipfile.ZipFile(written["zip"]) as zf:
            names = set(zf.namelist())
            self.assertIn("support-bundle.md", names)
            self.assertIn("last-run.json", names)
            self.assertIn("doctor.json", names)
            blob = zf.read("last-run.json").decode()
        self.assertNotIn(SECRET, blob)

    def test_transcript_is_opt_in(self):
        root = self._root()
        self.assertNotIn("## Transcript", support.build(root))
        self.assertIn("## Transcript", support.build(root, include_transcript=True))

    def test_broken_config_is_reported_not_crashed(self):
        root = self._root()
        (root / "samhati.json").write_text("{not json")
        text = support.build(root)
        self.assertIn("Could not read it", text)


class TestProblemPersistence(unittest.TestCase):
    def setUp(self):
        problems.reset()

    def test_nothing_is_written_when_there_are_no_problems(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(problems.persist(Path(d)))

    def test_problems_are_written_and_then_bundled(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            problems.add("missing-tool", "pytest", "not installed", "pip install pytest")
            saved = problems.persist(root)
            self.assertTrue(saved.is_file())
            text = support.build(root)
            self.assertIn("pytest", text)
            self.assertIn("Problems recorded", text)

    def test_a_problem_detail_is_masked(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            problems.add("other", "curl", "curl -H 'Authorization: Bearer " + SECRET + "'")
            problems.persist(root)
            self.assertNotIn(SECRET, support.build(root))


if __name__ == "__main__":
    unittest.main()
