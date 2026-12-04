"""Preflight and problem reporting: nothing silently swallowed, nothing misreported."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from samhati import cli, preflight, problems


class TestProblems(unittest.TestCase):
    def setUp(self):
        problems.reset()

    def test_empty_summary_is_empty(self):
        self.assertEqual(problems.PROBLEMS.summary(), "")
        self.assertEqual(problems.render(), "")

    def test_collects_and_renders(self):
        problems.add("missing-tool", "pytest", "not installed", "pip install pytest")
        text = problems.render()
        self.assertIn("pytest", text)
        self.assertIn("fix: pip install pytest", text)
        self.assertIn("1 problem(s)", text)

    def test_kinds_are_grouped(self):
        problems.add("missing-tool", "a")
        problems.add("missing-tool", "b")
        problems.add("config", "c")
        self.assertEqual(problems.PROBLEMS.by_kind(), {"missing-tool": 2, "config": 1})

    def test_limit_is_respected(self):
        p = problems.Problems(limit=3)
        for i in range(10):
            p.add("other", str(i))
        self.assertEqual(len(p), 3)

    def test_error_block_names_what_where_and_next(self):
        block = problems.error_block(RuntimeError("boom"), where="x.py:9")
        self.assertIn("RuntimeError: boom", block)
        self.assertIn("x.py:9", block)
        self.assertIn("--debug", block)
        self.assertIn("issues/new", block)

    def test_error_block_with_debug_has_a_traceback(self):
        try:
            raise ValueError("deep")
        except ValueError as e:
            block = problems.error_block(e, debug=True)
        self.assertIn("Traceback", block)
        self.assertIn("ValueError: deep", block)


class TestPreflight(unittest.TestCase):
    def test_python_check_passes_on_a_supported_interpreter(self):
        checks = preflight.check_python()
        self.assertEqual(checks[0].status, preflight.OK)

    def test_every_missing_tool_offers_a_fix(self):
        """The invariant, not the environment: if a check is not ok, it names a fix.
        (CI runners have cargo; a laptop may not. The rule must hold either way.)"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "Cargo.toml").write_text("[package]\nname='x'\n")
            (root / "src").mkdir()
            (root / "src" / "main.rs").write_text("fn main() {}\n")
            checks = preflight.check_toolchain(root)
        for c in checks:
            if c.status != preflight.OK:
                self.assertTrue(c.fixes, "%s has no fix" % c.id)
                self.assertIn("fix:", c.line())

    def test_fixes_are_known_for_common_tools(self):
        for tool in ("cargo", "pytest", "eslint", "readelf"):
            fixes = preflight._fixes_for(tool)
            self.assertTrue(fixes, tool)
            self.assertTrue(fixes[0].command, tool)

    def test_optional_missing_tool_still_shows_its_fix(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "pyproject.toml").write_text("[project]\nname='x'\n")
            (root / "a.py").write_text("x = 1\n")
            checks = preflight.check_toolchain(root)
        lint = next((c for c in checks if c.id == "python-lint"), None)
        if lint is not None and lint.status != preflight.OK:
            self.assertTrue(lint.fixes)
            self.assertIn("fix:", lint.line())

    def test_manual_fix_is_not_actionable(self):
        c = preflight.Check("x", "x", preflight.MISSING, "d",
                            [preflight.Fix("manual", "go to the website", "manual")])
        self.assertFalse(c.actionable)
        c2 = preflight.Check("y", "y", preflight.MISSING, "d",
                             [preflight.Fix("pip", "pip install x", "network")])
        self.assertTrue(c2.actionable)

    def test_no_provider_is_reported_as_missing(self):
        cfg = {"provider": "auto", "providers": {}}
        saved = {k: os.environ.pop(k, None) for k in
                 ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY",
                  "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "SUI_API_KEY")}
        try:
            checks = preflight.check_providers(cfg, probe=False)
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
        self.assertTrue(checks)
        self.assertEqual(checks[0].status, preflight.MISSING)
        self.assertTrue(checks[0].fixes)

    def test_render_has_a_summary_line(self):
        checks = preflight.run(Path.cwd(), cfg={"providers": {}}, probe=False)
        text = preflight.render(checks)
        self.assertIn("checks:", text)
        self.assertIn("ok", text)

    def test_summary_counts_every_status(self):
        checks = [preflight.Check("a", "a", preflight.OK),
                  preflight.Check("b", "b", preflight.MISSING),
                  preflight.Check("c", "c", preflight.OPTIONAL)]
        counts = preflight.summary(checks)
        self.assertEqual(counts[preflight.OK], 1)
        self.assertEqual(counts[preflight.MISSING], 1)

    def test_json_is_serialisable(self):
        checks = preflight.run(Path.cwd(), cfg={"providers": {}}, probe=False)
        payload = json.dumps([c.as_dict() for c in checks])
        self.assertIn('"status"', payload)

    def test_platform_specific_hint_is_not_offered_on_the_wrong_os(self):
        import platform
        fixes = preflight._fixes_for("otool")
        if platform.system() != "Darwin":
            for f in fixes:
                self.assertNotIn("xcode-select", f.command,
                                 "a macOS-only fix was offered on %s" % platform.system())


class TestCliDoctor(unittest.TestCase):
    def test_doctor_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["doctor", "--json", "--no-probe"])
        payload = json.loads(buf.getvalue())
        self.assertTrue(any(c["id"] == "python" for c in payload))
        self.assertEqual(code, 0, "doctor is a report; only --strict may fail")

    def test_doctor_human_output_names_missing_things(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli.main(["doctor", "--no-probe"])
        text = buf.getvalue()
        self.assertIn("checks:", text)
        self.assertTrue("MISS" in text or "Nothing missing" in text)

    def test_doctor_strict_fails_when_something_is_missing(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["doctor", "--json", "--no-probe", "--strict"])
        payload = json.loads(buf.getvalue())
        missing = [c for c in payload if c["status"] in ("missing", "broken", "degraded")]
        self.assertEqual(code, 1 if missing else 0)

    def test_doctor_never_offers_a_manual_step_to_run(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli.main(["doctor", "--no-probe"])
        text = buf.getvalue()
        if "can be fixed" in text:
            for line in text.splitlines():
                if line.strip().startswith(tuple("123456789")) and "check" not in line:
                    self.assertNotIn("https://", line)


if __name__ == "__main__":
    unittest.main()
