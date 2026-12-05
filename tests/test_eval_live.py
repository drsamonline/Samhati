"""Live evals: the cap is the feature. Every test here is about not spending money."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from samhati import eval_live, providers


class FakeProvider(providers.Provider):
    """A provider that answers correctly and reports usage, so cost accrues."""
    supports_stream = False

    def __init__(self, script, model="gpt-4o-mini"):
        super().__init__({"id": "openai", "kind": "openai", "model": model,
                          "base_url": "http://127.0.0.1:9/v1", "api_key": "x"}, model=model)
        self._script = list(script)

    def chat(self, messages, tools=None, max_tokens=4096, temperature=0.2):
        step = self._script.pop(0) if self._script else {"text": "done", "tool_calls": []}
        return {"text": step.get("text", ""), "tool_calls": step.get("tool_calls", []),
                "usage": {"prompt_tokens": 4000, "completion_tokens": 2000},
                "model": self.model, "raw": {}}


def cfg(model="gpt-4o-mini", key="x"):
    return {"provider": "openai", "model": model,
            "permissions": {"read": "allow", "write": "allow", "exec": "allow",
                            "destructive": "deny"},
            "providers": {"openai": {"kind": "openai", "base_url": "http://127.0.0.1:9/v1",
                                     "api_key": key, "model": model}}}


class TestRefusals(unittest.TestCase):
    def test_no_cap_is_refused(self):
        ready = eval_live.preflight(cfg(), None, None, None, False)
        self.assertFalse(ready["ok"])
        self.assertIn("--max-cost", ready["error"])
        self.assertIn("spends real money", ready["error"])

    def test_no_provider_is_refused(self):
        ready = eval_live.preflight({"providers": {}, "provider": "auto"}, None, None,
                                    1.0, False)
        self.assertFalse(ready["ok"])
        self.assertIn("no provider", ready["error"])

    def test_an_unpriced_model_is_refused_because_the_cap_cannot_apply(self):
        with mock.patch.object(providers, "build", return_value=FakeProvider([], "mystery-9000")):
            ready = eval_live.preflight(cfg("mystery-9000"), None, "mystery-9000", 1.0, False)
        self.assertFalse(ready["ok"])
        self.assertIn("cannot be enforced", ready["error"])

    def test_an_unpriced_model_runs_only_when_told(self):
        with mock.patch.object(providers, "build", return_value=FakeProvider([], "mystery-9000")):
            ready = eval_live.preflight(cfg("mystery-9000"), None, "mystery-9000", 1.0, True)
        self.assertTrue(ready["ok"])
        self.assertFalse(ready["priced"])

    def test_a_priced_model_passes(self):
        with mock.patch.object(providers, "build", return_value=FakeProvider([])):
            ready = eval_live.preflight(cfg(), None, None, 1.0, False)
        self.assertTrue(ready["ok"])
        self.assertTrue(ready["priced"])


class TestPlan(unittest.TestCase):
    def test_the_plan_says_nothing_has_been_spent(self):
        text = eval_live.plan(None, 3, 0.5, "gpt-4o-mini", "openai")
        self.assertIn("Nothing has been spent yet", text)
        self.assertIn("24", text, "8 tasks x 3 runs")
        self.assertIn("$0.5000", text)

    def test_the_plan_counts_one_task_correctly(self):
        text = eval_live.plan(["add-a-flag"], 2, 0.05, "m", "p")
        self.assertIn("tasks      1", text)
        self.assertIn("total runs 2", text)


class TestCap(unittest.TestCase):
    def test_the_run_stops_when_the_cap_is_reached(self):
        """$0.01 cap, $0.0018 a run: a handful run, the rest are marked not run."""
        with mock.patch.object(providers, "build",
                               return_value=FakeProvider([{"text": "done", "tool_calls": []}])):
            report = eval_live.run(task_ids=["add-a-flag"], runs=8, max_cost=0.004,
                                   cfg=cfg())
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["capped"])
        skipped = [r for r in report["results"] if r.get("skipped")]
        self.assertTrue(skipped, "the cap did not stop anything")
        self.assertLessEqual(report["spent"], 0.004 + 0.002)
        self.assertIn("cap", skipped[0]["why"])

    def test_a_generous_cap_runs_everything(self):
        with mock.patch.object(providers, "build",
                               return_value=FakeProvider([{"text": "done", "tool_calls": []}])):
            report = eval_live.run(task_ids=["add-a-flag"], runs=2, max_cost=10.0, cfg=cfg())
        self.assertFalse(report["capped"])
        self.assertEqual(len([r for r in report["results"] if not r.get("skipped")]), 2)


class TestReport(unittest.TestCase):
    def test_a_rate_not_a_tick(self):
        with mock.patch.object(providers, "build",
                               return_value=FakeProvider([{"text": "no change", "tool_calls": []}])):
            report = eval_live.run(task_ids=["add-a-flag"], runs=2, max_cost=10.0, cfg=cfg())
        summary = report["summary"]
        self.assertEqual(summary["runs"], 2)
        self.assertEqual(summary["passed"], 0)
        self.assertEqual(summary["rate"], 0.0)
        text = eval_live.render(report)
        self.assertIn("0/2", text)
        self.assertIn("signal, not a measurement", text)

    def test_cost_is_reported(self):
        with mock.patch.object(providers, "build",
                               return_value=FakeProvider([{"text": "done", "tool_calls": []}])):
            report = eval_live.run(task_ids=["add-a-flag"], runs=1, max_cost=10.0, cfg=cfg())
        self.assertGreater(report["spent"], 0)
        self.assertIn("$", eval_live.render(report))

    def test_runs_are_capped_at_ten(self):
        with mock.patch.object(providers, "build",
                               return_value=FakeProvider([{"text": "done", "tool_calls": []}])):
            report = eval_live.run(task_ids=["add-a-flag"], runs=99, max_cost=100.0, cfg=cfg())
        self.assertLessEqual(len([r for r in report["results"] if not r.get("skipped")]),
                             eval_live.MAX_RUNS)

    def test_a_refused_run_renders_the_reason(self):
        text = eval_live.render({"ok": False, "error": "no cap"})
        self.assertIn("refused", text)
        self.assertIn("no cap", text)


class TestBaseline(unittest.TestCase):
    def test_baseline_round_trip_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            report = {"ok": True, "model": "gpt-4o-mini", "provider": "openai",
                      "summary": {"tasks": [{"task": "a", "rate": 0.5}], "rate": 0.5,
                                  "runs": 2, "passed": 1, "spent": 0.01}}
            path = eval_live.save_baseline(report, root)
            self.assertTrue(path.is_file())
            after = dict(report, summary=dict(report["summary"],
                                              tasks=[{"task": "a", "rate": 1.0}], rate=1.0))
            diff = eval_live.compare(after, root)
        self.assertEqual(diff["improved"], ["a"])
        self.assertIn("improved", eval_live.render_compare(diff))

    def test_a_refused_report_saves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(eval_live.save_baseline({"ok": False}, Path(d)))


if __name__ == "__main__":
    unittest.main()
