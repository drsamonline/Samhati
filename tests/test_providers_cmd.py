"""`samhati providers`: the onboarding view for someone starting on a free route."""
import json
import os
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock

from samhati import cli


def run(*argv):
    buf = StringIO()
    with redirect_stdout(buf):
        code = cli.main(list(argv))
    return code, buf.getvalue()


class TestProviders(unittest.TestCase):
    def test_every_route_is_listed(self):
        code, out = run("providers")
        self.assertEqual(code, 0)
        for name in ("sui", "openai", "anthropic", "gemini", "groq", "ollama"):
            self.assertIn(name, out)

    def test_a_key_that_is_set_reads_ready(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "x"}):
            _, out = run("providers")
        line = next(l for l in out.splitlines() if l.startswith("groq"))
        self.assertIn("ready", line)

    def test_a_key_that_is_missing_names_the_variable(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}, clear=False):
            _, out = run("providers")
        line = next(l for l in out.splitlines() if l.startswith("groq"))
        self.assertIn("GROQ_API_KEY", line)

    def test_free_and_ready_are_different_questions(self):
        _, out = run("providers")
        self.assertIn("yes (local)", out)
        self.assertIn("yes (key)", out)

    def test_json_is_machine_readable(self):
        code, out = run("providers", "--json")
        rows = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(any(r["id"] == "sui" for r in rows))
        self.assertIn("configured", rows[0])


if __name__ == "__main__":
    unittest.main()
