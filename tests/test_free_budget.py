"""Small windows and limited quota: the two constraints a free route actually imposes."""
import json
import tempfile
import unittest
from pathlib import Path

from samhati import agent as agent_mod, context, gates, session as session_mod
from samhati import skills as skills_mod
from samhati.providers import MockProvider


PERMS = {"read": "allow", "write": "allow", "exec": "allow", "destructive": "deny"}


def build(root, cfg=None, script=None):
    cfg = dict(cfg or {"context_tokens": 60000})
    cfg.setdefault("permissions", PERMS)
    gate = gates.Gate(cfg["permissions"], prompter=None)
    sess = session_mod.Session(root=root / ".samhati")
    return agent_mod.Agent(MockProvider(script or [{"text": "done", "tool_calls": []}]),
                           root=root, cfg=cfg, gate=gate, session=sess,
                           skills=skills_mod.SkillLibrary([]))


class TestBudget(unittest.TestCase):
    def test_the_budget_comes_from_config(self):
        with tempfile.TemporaryDirectory() as d:
            ag = build(Path(d), {"context_tokens": 8000})
            self.assertEqual(ag.budget(), 8000)

    def test_a_nonsense_budget_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            ag = build(Path(d), {"context_tokens": "lots"})
            self.assertEqual(ag.budget(), 60000)

    def test_a_small_window_gets_the_tight_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.py").write_text("def f():\n    return 1\n")
            small = build(root, {"context_tokens": 8000,
                                 "permissions": {"read": "allow"}})
            large = build(root, {"context_tokens": 200000,
                                 "permissions": {"read": "allow"}})
            tight = small.system_prompt(tight=True)
            full = large.system_prompt(tight=False)
        self.assertLess(len(tight), len(full))
        self.assertNotIn("## Outline", tight)
        self.assertIn("## Outline", full)

    def test_a_small_window_never_overflows_the_prompt_alone(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for n in range(40):
                (root / ("f%d.py" % n)).write_text("def fn_%d():\n    return %d\n" % (n, n))
            ag = build(root, {"context_tokens": 8000, "permissions": {"read": "allow"}})
            ag._ensure_system_prompt()
            used = context.estimate_tokens(ag.messages[0]["content"])
        self.assertLessEqual(used, 4000, "the system prompt alone took half the window")

    def test_the_system_message_is_inserted_once(self):
        with tempfile.TemporaryDirectory() as d:
            ag = build(Path(d), {"context_tokens": 8000, "permissions": {"read": "allow"}})
            ag._ensure_system_prompt()
            ag._ensure_system_prompt()
            ag._ensure_system_prompt()
            roles = [m["role"] for m in ag.messages]
        self.assertEqual(roles.count("system"), 1)


class TestRepeatGuard(unittest.TestCase):
    def test_the_same_call_three_times_is_stopped(self):
        call = {"id": "c", "name": "read_file",
                "arguments": json.dumps({"path": "a.txt"})}
        script = [{"tool_calls": [dict(call)]}, {"tool_calls": [dict(call)]},
                  {"tool_calls": [dict(call)]}, {"tool_calls": [dict(call)]},
                  {"text": "stopped", "tool_calls": []}]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.txt").write_text("hello")
            ag = build(root, script=script)
            result = ag.run("read it", max_steps=6, verify=False)
        tool_messages = [m for m in result["messages"] if m.get("role") == "tool"]
        self.assertTrue(any("STOPPED" in str(m.get("content")) for m in tool_messages),
                        [m.get("content") for m in tool_messages])

    def test_different_arguments_are_not_a_loop(self):
        def call(path):
            return {"id": "c", "name": "read_file",
                    "arguments": json.dumps({"path": path})}
        script = [{"tool_calls": [call("a.txt")]}, {"tool_calls": [call("b.txt")]},
                  {"tool_calls": [call("a.txt")]}, {"text": "done", "tool_calls": []}]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.txt").write_text("a")
            (root / "b.txt").write_text("b")
            ag = build(root, script=script)
            result = ag.run("read them", max_steps=6, verify=False)
        tool_messages = [m for m in result["messages"] if m.get("role") == "tool"]
        self.assertFalse(any("STOPPED" in str(m.get("content")) for m in tool_messages))


if __name__ == "__main__":
    unittest.main()
