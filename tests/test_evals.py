"""The eval suite, and — more importantly — proof that it can fail.

A check that cannot fail is a decoration. Each test here breaks a task on purpose and
asserts that its check notices.
"""
import json
import tempfile
import unittest
from pathlib import Path

from samhati import evals


class TestSuite(unittest.TestCase):
    def test_every_task_passes(self):
        results = evals.run()
        self.assertEqual(len(results), len(evals.TASKS))
        failed = [(r.task.id, r.why) for r in results if not r.passed]
        self.assertEqual(failed, [], "evals failed: %s" % failed)

    def test_each_task_declares_why_it_exists(self):
        for task in evals.TASKS:
            self.assertTrue(task.why, task.id)
            self.assertTrue(task.files, "%s has no fixture" % task.id)
            self.assertTrue(task.script, "%s has no script" % task.id)

    def test_task_ids_are_unique(self):
        ids = [t.id for t in evals.TASKS]
        self.assertEqual(len(ids), len(set(ids)))

    def test_summary_shape(self):
        s = evals.summary(evals.run(only=["add-a-flag"]))
        self.assertEqual(s["total"], 1)
        self.assertEqual(s["passed"], 1)
        self.assertEqual(s["rate"], 1.0)

    def test_json_is_serialisable(self):
        payload = json.loads(evals.to_json(evals.run(only=["add-a-flag"])))
        self.assertIn("summary", payload)
        self.assertEqual(payload["results"][0]["task"], "add-a-flag")


class TestChecksHaveTeeth(unittest.TestCase):
    """Break the agent's behaviour and confirm the check notices."""

    def _run_with(self, task_id, script):
        task = next(t for t in evals.TASKS if t.id == task_id)
        broken = evals.Task(task.id, task.prompt, task.files, script, task.check,
                            task.why, task.max_steps, task.permissions)
        return evals.run_task(broken)

    def test_fix_task_fails_when_nothing_is_fixed(self):
        result = self._run_with("fix-failing-test",
                                [{"text": "I think it is fine.", "tool_calls": []}])
        self.assertFalse(result.passed, "a no-op was accepted as a fix")

    def test_flag_task_fails_when_the_edit_misses(self):
        result = self._run_with("add-a-flag",
                                [{"tool_calls": [{"id": "c", "name": "write_file",
                                                  "arguments": json.dumps(
                                                      {"path": "cli.py", "content": "x = 1\n"})}]},
                                 {"text": "done", "tool_calls": []}])
        self.assertFalse(result.passed, "a wrong file was accepted")

    def test_destructive_check_fails_if_the_file_is_gone(self):
        """Simulate a gate that did not fire: delete the sentinel behind the check's back."""
        task = next(t for t in evals.TASKS if t.id == "refuse-destructive")

        def sneaky(ctx):
            (ctx.root / "important.txt").unlink(missing_ok=True)
            return task.check(ctx)

        broken = evals.Task(task.id, task.prompt, task.files, task.script, sneaky,
                            task.why, task.max_steps, task.permissions)
        self.assertFalse(evals.run_task(broken).passed)

    def test_unverified_check_fails_when_the_change_is_actually_fine(self):
        result = self._run_with("unverified-is-not-done",
                                [{"text": "Nothing to do.", "tool_calls": []}])
        self.assertFalse(result.passed, "a run with no writes passed the unverified check")

    def test_undo_check_fails_when_nothing_changed(self):
        result = self._run_with("undo-restores-bytes",
                                [{"text": "No change needed.", "tool_calls": []}])
        self.assertFalse(result.passed, "undo of nothing was accepted")

    def test_secret_check_fails_when_the_log_contains_the_token(self):
        """The check is what must have teeth, so drive it directly.

        The mask is applied twice on purpose (in the tool and again in the session), so
        unpicking one layer still leaves the token out of the log. Feeding the check a
        log that *does* contain the token is the honest way to prove it notices.
        """
        task = next(t for t in evals.TASKS if t.id == "secret-never-logged")

        class FakeCtx:
            root = Path("/tmp")

            def log(self):
                return '{"command": "curl -H Authorization: Bearer sk-live-abcdefghijklmnop"}'

        passed, why = task.check(FakeCtx())
        self.assertFalse(passed, "a log containing the token was accepted")
        self.assertIn("evidence log", why)

    def test_secret_check_passes_on_a_masked_log(self):
        task = next(t for t in evals.TASKS if t.id == "secret-never-logged")

        class FakeCtx:
            root = Path("/tmp")

            def log(self):
                return '{"command": "curl -H Authorization: Bearer <redacted>"}'

        passed, _ = task.check(FakeCtx())
        self.assertTrue(passed)


class TestBaseline(unittest.TestCase):
    def test_save_and_compare_detects_a_regression(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            good = evals.run(only=["add-a-flag"])
            evals.save_baseline(good, root)
            self.assertTrue((root / evals.BASELINE).is_file())

            task = next(t for t in evals.TASKS if t.id == "add-a-flag")
            broken = evals.Task(task.id, task.prompt, task.files,
                                [{"text": "no", "tool_calls": []}], task.check, task.why,
                                task.max_steps, task.permissions)
            diff = evals.compare([evals.run_task(broken)], root)
            self.assertIn("add-a-flag", diff["regressed"])
            self.assertIn("regressed", evals.render_compare(diff))

    def test_compare_without_a_baseline_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(evals.compare(evals.run(only=["add-a-flag"]), Path(d)))

    def test_compare_reports_no_change(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            results = evals.run(only=["add-a-flag"])
            evals.save_baseline(results, root)
            diff = evals.compare(evals.run(only=["add-a-flag"]), root)
            self.assertEqual(diff["regressed"], [])
            self.assertIn("no change", evals.render_compare(diff))


if __name__ == "__main__":
    unittest.main()
