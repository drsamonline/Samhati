"""The stdlib guard must be right on every interpreter it claims to support.

pyproject says `requires-python = ">=3.9"` and CI runs this guard on 3.9, where
`sys.stdlib_module_names` does not exist. The hand-written fallback list that
used to stand in for it was missing `dataclasses`, so `samhati/approval.py:40`
was reported as a third-party import and the py3.9 job went red while 3.10-3.13
stayed green. These tests pin the fix: the fallback is derived from the
interpreter, and the guard still fails a genuinely third-party import.
"""
import os
import pathlib
import runpy
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "stdlib_only.py"


def _load():
    """Import the script as a module without running its __main__ block."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("stdlib_only_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StdlibFallbackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_scan_finds_the_module_the_old_list_missed(self):
        names = self.mod._scan_stdlib()
        # The regression itself: 3.7+ stdlib modules a hand-written list forgot.
        for name in ("dataclasses", "zoneinfo", "graphlib", "contextvars"):
            self.assertIn(name, names)
        # Ordinary stdlib of every version.
        for name in ("json", "os", "pathlib", "unittest", "typing"):
            self.assertIn(name, names)

    def test_scan_does_not_swallow_installed_packages(self):
        names = self.mod._scan_stdlib()
        for name in ("pip", "setuptools", "pytest", "site-packages"):
            self.assertNotIn(name, names)

    def test_stdlib_names_prefers_the_interpreter_list(self):
        names = self.mod.stdlib_names()
        self.assertIn("dataclasses", names)
        self.assertIn("json", names)

    def test_the_guard_passes_a_file_that_imports_dataclasses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "approval.py"
            path.write_text("import dataclasses\nimport zoneinfo\n", encoding="utf-8")
            self.assertEqual(self.mod.offenders(path), [])

    def test_the_guard_still_fails_a_third_party_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "needs_requests.py"
            path.write_text("import requests\n", encoding="utf-8")
            problems = self.mod.offenders(path)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("requests", problems[0])

    def test_an_optional_import_is_still_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "optional.py"
            path.write_text(
                "try:\n    import requests\nexcept ImportError:\n    requests = None\n",
                encoding="utf-8",
            )
            self.assertEqual(self.mod.offenders(path), [])


class Python39ConditionTest(unittest.TestCase):
    """Reproduce the 3.9 condition exactly: no `sys.stdlib_module_names`."""

    def test_guard_is_clean_without_stdlib_module_names(self):
        code = (
            "import sys, runpy\n"
            "del sys.stdlib_module_names\n"
            "runpy.run_path(%r, run_name='__main__')\n" % str(SCRIPT)
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("stdlib only", proc.stdout)

    def test_the_same_condition_still_catches_a_real_offender(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "needs_requests.py"
            path.write_text("import requests\n", encoding="utf-8")
            code = (
                "import sys, runpy\n"
                "del sys.stdlib_module_names\n"
                "sys.argv = ['stdlib_only.py', %r]\n"
                "runpy.run_path(%r, run_name='__main__')\n" % (str(path), str(SCRIPT))
            )
            proc = subprocess.run(
                [sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("requests", proc.stdout)


if __name__ == "__main__":
    unittest.main()
