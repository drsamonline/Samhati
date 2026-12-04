"""The loop, end to end, against a scripted provider. No network, no key."""
import json
import tempfile
import unittest
from pathlib import Path

from samhati import agent as agent_mod, gates, session as session_mod, skills as skills_mod
from samhati.providers import MockProvider
from samhati.undo import UndoLog


def make_agent(root, script, permissions=None):
    perms = {"read": "allow", "write": "allow", "exec": "allow", "destructive": "deny"}
    perms.update(permissions or {})
    gate = gates.Gate(perms, prompter=None)
    sess = session_mod.Session(root=root / ".samhati", task="t")
    ag = agent_mod.Agent(MockProvider(script), root=root, gate=gate, session=sess,
                         skills=skills_mod.SkillLibrary([]))
    return ag


class TestAgentLoop(unittest.TestCase):
    def test_read_then_answer(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.txt").write_text("hello\n")
            script = [
                {"text": "reading", "tool_calls": [{"id": "1", "name": "read_file",
                                                    "arguments": json.dumps({"path": "a.txt"})}]},
                {"text": "The file says hello.", "tool_calls": []},
            ]
            ag = make_agent(root, script)
            res = ag.run("what does a.txt say?", verify=False)
            self.assertIn("hello", json.dumps(ag.messages))
            self.assertEqual(res["text"], "The file says hello.")
            self.assertEqual(res["session"]["tool_calls"], 1)

    def test_write_is_undoable(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            target = root / "new.txt"
            script = [
                {"tool_calls": [{"id": "1", "name": "write_file",
                                 "arguments": json.dumps({"path": "new.txt", "content": "v1"})}]},
                {"text": "done", "tool_calls": []},
            ]
            ag = make_agent(root, script)
            ag.run("create new.txt", verify=False)
            self.assertEqual(target.read_text(), "v1")
            self.assertEqual(ag.session.writes, 1)
            ag.undo.undo(1)
            self.assertFalse(target.exists())

    def test_edit_restores_original_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / "c.py"
            f.write_text("x = 1\n")
            script = [
                {"tool_calls": [{"id": "1", "name": "edit_file",
                                 "arguments": json.dumps({"path": "c.py", "old_string": "x = 1",
                                                          "new_string": "x = 2"})}]},
                {"text": "done", "tool_calls": []},
            ]
            ag = make_agent(root, script)
            ag.run("bump x", verify=False)
            self.assertEqual(f.read_text(), "x = 2\n")
            ag.undo.undo(1)
            self.assertEqual(f.read_text(), "x = 1\n")

    def test_denied_command_does_not_stop_the_loop(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            script = [
                {"tool_calls": [{"id": "1", "name": "run_shell",
                                 "arguments": json.dumps({"command": "rm -rf ~"})}]},
                {"text": "I will not do that.", "tool_calls": []},
            ]
            ag = make_agent(root, script)
            res = ag.run("delete my home", verify=False)
            self.assertEqual(res["session"]["denied"], 1)
            self.assertIn("DENIED", json.dumps(ag.messages))
            self.assertEqual(res["text"], "I will not do that.")

    def test_path_escape_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            script = [
                {"tool_calls": [{"id": "1", "name": "read_file",
                                 "arguments": json.dumps({"path": "../../etc/passwd"})}]},
                {"text": "refused", "tool_calls": []},
            ]
            ag = make_agent(root, script)
            ag.run("read outside", verify=False)
            self.assertIn("escapes the project root", json.dumps(ag.messages))

    def test_step_budget_is_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            loop = [{"tool_calls": [{"id": str(i), "name": "list_dir", "arguments": "{}"}]}
                    for i in range(20)]
            ag = make_agent(root, loop)
            res = ag.run("spin", max_steps=3, verify=False)
            self.assertEqual(res["session"]["steps"], 3)

    def test_bad_json_arguments_are_reported_not_fatal(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            script = [{"tool_calls": [{"id": "1", "name": "read_file", "arguments": "{not json"}]},
                      {"text": "ok", "tool_calls": []}]
            ag = make_agent(root, script)
            res = ag.run("x", verify=False)
            self.assertIn("not valid JSON", json.dumps(ag.messages))
            self.assertEqual(res["status"], "done")

    def test_unverified_when_tests_fail(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "pyproject.toml").write_text("[project]\nname='x'\n")
            (root / "tests").mkdir()
            (root / "tests" / "test_x.py").write_text("def test_a():\n    assert False\n")
            script = [
                {"tool_calls": [{"id": "1", "name": "write_file",
                                 "arguments": json.dumps({"path": "x.py", "content": "y = 1\n"})}]},
                {"text": "done", "tool_calls": []},
                {"text": "I could not fix it.", "tool_calls": []},
            ]
            ag = make_agent(root, script)
            res = ag.run("break things", verify=True)
            self.assertEqual(res["session"]["verified"], False)
            self.assertEqual(res["status"], "unverified")


class TestVerification(unittest.TestCase):
    def test_explicit_command(self):
        from samhati import tools
        with tempfile.TemporaryDirectory() as d:
            ok, cmd, out = tools.run_verification(Path(d), 'python3 -c "print(1)"')
            self.assertTrue(ok, out)

    def test_no_verifier(self):
        from samhati import tools
        with tempfile.TemporaryDirectory() as d:
            ok, cmd, out = tools.run_verification(Path(d))
            self.assertFalse(ok)
            self.assertEqual(cmd, "")


if __name__ == "__main__":
    unittest.main()
