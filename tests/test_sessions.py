"""Cost accounting and resumable sessions.

Tokens are factual; cost is derived and labelled. A session that stops can be resumed
with its history, its totals and its identity intact.
"""
import json
import tempfile
import unittest
from pathlib import Path

from samhati import agent as agent_mod, cli, cost, gates, session as session_mod
from samhati import skills as skills_mod
from samhati.providers import MockProvider


class TestCost(unittest.TestCase):
    def test_openai_usage_normalises(self):
        u = cost.normalise_usage({"prompt_tokens": 100, "completion_tokens": 50,
                                  "total_tokens": 150})
        self.assertEqual((u["prompt"], u["completion"], u["total"]), (100, 50, 150))
        self.assertTrue(u["known"])

    def test_anthropic_usage_normalises(self):
        u = cost.normalise_usage({"input_tokens": 10, "output_tokens": 5})
        self.assertEqual((u["prompt"], u["completion"]), (10, 5))
        self.assertTrue(u["known"])

    def test_gemini_usage_normalises(self):
        u = cost.normalise_usage({"promptTokenCount": 7, "candidatesTokenCount": 3})
        self.assertEqual((u["prompt"], u["completion"]), (7, 3))

    def test_missing_usage_is_unknown_not_zero(self):
        u = cost.normalise_usage({})
        self.assertFalse(u["known"])
        self.assertEqual(cost.format_tokens(u), "tokens unknown")

    def test_estimate_matches_the_price_table(self):
        # 1M in + 1M out of a $3/$15 model is $18
        est = cost.estimate({"prompt": 1_000_000, "completion": 1_000_000},
                            "claude-sonnet-4-20250514")
        self.assertTrue(est["known"])
        self.assertAlmostEqual(est["usd"], 18.0, places=4)

    def test_an_unknown_model_reports_unknown_not_free(self):
        est = cost.estimate({"prompt": 1000, "completion": 1000}, "some-new-model-9000")
        self.assertFalse(est["known"])
        self.assertIsNone(est["usd"])
        self.assertIn("no list price", est["reason"])

    def test_a_local_model_is_free(self):
        est = cost.estimate({"prompt": 10_000, "completion": 10_000}, "local", "ollama")
        self.assertTrue(est["known"])
        self.assertEqual(est["usd"], 0.0)
        self.assertEqual(cost.format_usd(0.0), "free")

    def test_config_override_wins(self):
        est = cost.estimate({"prompt": 1_000_000, "completion": 0}, "my-model",
                            overrides={"my-model": [2.0, 4.0]})
        self.assertTrue(est["known"])
        self.assertAlmostEqual(est["usd"], 2.0)

    def test_dated_variant_matches_by_prefix(self):
        self.assertIsNotNone(cost.price_for("claude-sonnet-4-20250929"))

    def test_formatting(self):
        self.assertEqual(cost.format_usd(0.0004), "$0.0004")
        self.assertEqual(cost.format_usd(1.5), "$1.50")
        self.assertEqual(cost.format_usd(None), "unknown")
        self.assertEqual(cost.format_int(1234), "1.2k")
        self.assertEqual(cost.format_int(2_500_000), "2.5M")


class TestSessionCost(unittest.TestCase):
    def test_usage_accumulates_and_prices(self):
        with tempfile.TemporaryDirectory() as d:
            s = session_mod.Session(root=Path(d), model="claude-sonnet-4-20250514",
                                    provider="anthropic")
            s.add_usage({"input_tokens": 1_000_000, "output_tokens": 0})
            s.add_usage({"input_tokens": 0, "output_tokens": 1_000_000})
            self.assertEqual(s.usage["prompt"], 1_000_000)
            self.assertEqual(s.usage["completion"], 1_000_000)
            self.assertTrue(s.cost_known)
            self.assertAlmostEqual(s.cost_usd, 18.0, places=4)

    def test_summary_carries_tokens_and_cost(self):
        with tempfile.TemporaryDirectory() as d:
            s = session_mod.Session(root=Path(d), model="gpt-4o-mini", provider="openai")
            s.add_usage({"prompt_tokens": 1000, "completion_tokens": 1000})
            summary = s.summary()
            self.assertIn("tokens", summary)
            self.assertTrue(summary["cost_known"])
            self.assertGreater(summary["cost_usd"], 0)

    def test_state_round_trips(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            s = session_mod.Session(root=root, model="gpt-4o-mini", task="add a flag")
            s.add_usage({"prompt_tokens": 10, "completion_tokens": 5})
            path = s.save_state([{"role": "user", "content": "hi"}])
            self.assertTrue(path.is_file())
            loaded = session_mod.Session.load_state(path)
            self.assertEqual(loaded["task"], "add a flag")
            self.assertEqual(loaded["tokens"]["prompt"], 10)
            self.assertEqual(loaded["messages"][0]["content"], "hi")

    def test_a_secret_in_a_saved_message_is_masked(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            s = session_mod.Session(root=root)
            path = s.save_state([{"role": "tool", "content":
                                  "curl -H 'Authorization: Bearer sk-abcdefghijklmnop1234'"}])
            self.assertNotIn("sk-abcdefghijklmnop1234", path.read_text())

    def test_list_and_latest(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(3):
                s = session_mod.Session(root=root, task="task %d" % i)
                s.id = "2026010%d-000000" % i
                s.save_state()
            states = session_mod.Session.list_states(root)
            self.assertEqual(len(states), 3)
            self.assertEqual(states[0]["session"], "20260102-000000")
            self.assertEqual(session_mod.Session.latest_state(root)["task"], "task 2")


class TestResume(unittest.TestCase):
    def _agent(self, root):
        gate = gates.Gate({"read": "allow", "write": "allow", "exec": "allow",
                           "destructive": "deny"}, prompter=None)
        sess = session_mod.Session(root=root / ".samhati", model="gpt-4o-mini")
        return agent_mod.Agent(MockProvider([{"text": "carried on"}]), root=root, gate=gate,
                               session=sess, skills=skills_mod.SkillLibrary([]))

    def test_resume_keeps_history_and_totals(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ag = self._agent(root)
            state = {"session": "S1", "task": "original task", "status": "unverified",
                     "tokens": {"prompt": 500, "completion": 100, "total": 600, "known": True},
                     "cost_usd": 0.01, "cost_known": True,
                     "messages": [{"role": "system", "content": "old"},
                                  {"role": "user", "content": "first"},
                                  {"role": "assistant", "content": "did some work"}]}
            res = agent_mod.resume(ag, state, "finish it")
            self.assertEqual(res["text"], "carried on")
            self.assertEqual(ag.session.id, "S1")
            self.assertEqual(ag.session.usage["prompt"], 500)
            sent = ag.provider.seen[-1]["messages"]
            self.assertTrue(any(m.get("content") == "did some work" for m in sent),
                            "the earlier turn must be in the history")

    def test_resume_refreshes_the_system_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ag = self._agent(root)
            state = {"session": "S2", "messages": [{"role": "system", "content": "stale"},
                                                   {"role": "user", "content": "x"}]}
            agent_mod.resume(ag, state, "go")
            sent = ag.provider.seen[-1]["messages"]
            self.assertNotEqual(sent[0]["content"], "stale")
            self.assertIn("Samhati", sent[0]["content"])

    def test_a_run_persists_its_state(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ag = self._agent(root)
            ag.run("do a thing", verify=False)
            saved = list((root / ".samhati" / "sessions").glob("*.json"))
            self.assertTrue(saved)
            data = json.loads(saved[0].read_text())
            self.assertEqual(data["turns"][0]["task"], "do a thing")


class TestCliSessions(unittest.TestCase):
    def test_sessions_with_none_saved(self):
        import io
        from contextlib import redirect_stdout
        import os
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = cli.main(["sessions"])
            finally:
                os.chdir(old)
        self.assertEqual(code, 0)
        self.assertIn("no saved sessions", buf.getvalue())

    def test_sessions_lists_a_saved_one(self):
        import io
        from contextlib import redirect_stdout
        import os
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            s = session_mod.Session(root=root / ".samhati", task="add pagination",
                                    model="gpt-4o-mini")
            s.add_usage({"prompt_tokens": 1000, "completion_tokens": 500})
            s.save_state()
            os.chdir(root)
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    cli.main(["sessions"])
            finally:
                os.chdir(old)
        text = buf.getvalue()
        self.assertIn("add pagination", text)
        self.assertIn("$", text)


if __name__ == "__main__":
    unittest.main()
