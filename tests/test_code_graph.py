"""code_graph: the external code-graph tool, including what it does when absent.

The tool has one job that matters for trust: when graphicle is not installed it must say
so, not return an empty string. An empty result reads to a model as "no callers", and a
model that believes a function has no callers will change its signature.
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from samhati import gates, session as session_mod, skills as skills_mod, context
from samhati import tools as tools_mod
from samhati.undo import UndoLog


def ctx_for(root):
    gate = gates.Gate({"read": "allow", "write": "allow", "exec": "allow",
                       "destructive": "deny"}, prompter=None)
    sess = session_mod.Session(root=root / ".samhati")
    undo = UndoLog(root / ".samhati" / "undo", sess.id)
    return tools_mod.ToolContext(root=root, gate=gate, undo=undo, session=sess,
                                 index=context.RepoIndex(root), skills=skills_mod.SkillLibrary([]))


def tool_by_name(name):
    for t in tools_mod.default_tools(True):
        if t.name == name:
            return t
    raise AssertionError("no tool named %s" % name)


class TestCodeGraph(unittest.TestCase):
    def test_tool_is_registered_read_only(self):
        t = tool_by_name("code_graph")
        self.assertEqual(t.tier, gates.READ)
        modes = t.parameters["properties"]["mode"]["enum"]
        for m in ("context", "ask", "graph", "status", "sync"):
            self.assertIn(m, modes)

    def test_missing_binary_says_so_instead_of_returning_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ctx = ctx_for(root)
            with mock.patch("shutil.which", return_value=None):
                out = tool_by_name("code_graph").fn(ctx, {"mode": "context"})
            self.assertIn("not installed", out)
            self.assertIn("repo_map", out)
            self.assertNotEqual(out.strip(), "")

    def test_bad_mode_is_rejected_before_anything_runs(self):
        with tempfile.TemporaryDirectory() as d:
            ctx = ctx_for(Path(d))
            out = tool_by_name("code_graph").fn(ctx, {"mode": "delete-everything"})
            self.assertTrue(out.startswith("ERROR: mode must be one of"))

    def test_binary_output_is_passed_through_and_truncated(self):
        with tempfile.TemporaryDirectory() as d:
            ctx = ctx_for(Path(d))
            fake = mock.Mock(returncode=0, stdout='{"callers": ["a.py:12"]}', stderr="")
            with mock.patch("shutil.which", return_value="/usr/bin/graphicle"), \
                 mock.patch("subprocess.run", return_value=fake) as run:
                out = tool_by_name("code_graph").fn(ctx, {"mode": "ask", "query": "who calls main"})
            self.assertIn("a.py:12", out)
            argv = run.call_args[0][0]
            self.assertEqual(argv[0], "/usr/bin/graphicle")
            self.assertEqual(argv[1], "ask")
            self.assertIn("who calls main", argv)
            self.assertIn("--json", argv)

    def test_empty_stdout_is_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as d:
            ctx = ctx_for(Path(d))
            fake = mock.Mock(returncode=0, stdout="", stderr="index empty")
            with mock.patch("shutil.which", return_value="/usr/bin/graphicle"), \
                 mock.patch("subprocess.run", return_value=fake):
                out = tool_by_name("code_graph").fn(ctx, {"mode": "context"})
            self.assertIn("returned nothing", out)
            self.assertIn("index empty", out)


if __name__ == "__main__":
    unittest.main()
