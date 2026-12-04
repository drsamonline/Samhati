"""Delegation: isolation, parallelism, and the refusal to merge."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from samhati import delegate as delegate_mod
from samhati import providers


def make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.txt").write_text("one\n")
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    import os
    subprocess.run(["git", "init", "-q"], cwd=root, check=True,
                   env={**os.environ, **env})
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, env={**os.environ, **env})
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True,
                   env={**os.environ, **env})
    return root


def cfg_for(perms=None):
    """A provider that resolves without a network: the test replaces build() anyway."""
    return {"provider": "mock", "model": "mock",
            "permissions": perms or {"read": "allow", "write": "allow", "exec": "allow",
                                     "destructive": "deny"},
            "providers": {"mock": {"kind": "openai", "base_url": "http://127.0.0.1:9/v1",
                                   "api_key": "test", "model": "mock"}}}


class TestPrepare(unittest.TestCase):
    def test_one_worktree_per_task(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_repo(Path(d) / "repo")
            tasks = [delegate_mod.Task("t1", "a"), delegate_mod.Task("t2", "b")]
            prepared = delegate_mod.prepare(root, tasks)
        self.assertEqual(len(prepared), 2)
        for entry in prepared:
            self.assertIsNone(entry["error"])
            self.assertEqual(entry["kind"], "worktree")

    def test_a_non_repo_falls_back_to_a_copy(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "plain"
            root.mkdir()
            (root / "x.txt").write_text("hi")
            prepared = delegate_mod.prepare(root, [delegate_mod.Task("t1", "a")])
        self.assertEqual(prepared[0]["kind"], "copy")
        self.assertIsNone(prepared[0]["error"])

    def test_each_tree_is_independent(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_repo(Path(d) / "repo")
            prepared = delegate_mod.prepare(
                root, [delegate_mod.Task("t1", "a"), delegate_mod.Task("t2", "b")])
            (prepared[0]["path"] / "a.txt").write_text("changed by t1\n")
            self.assertEqual((prepared[1]["path"] / "a.txt").read_text(), "one\n")
            self.assertEqual((root / "a.txt").read_text(), "one\n",
                             "the original tree must be untouched")


class TestRun(unittest.TestCase):
    def test_a_task_runs_in_its_own_tree(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_repo(Path(d) / "repo")
            entry = delegate_mod.prepare(root, [delegate_mod.Task("t1", "write a file")])[0]
            script = [{"tool_calls": [{"id": "c", "name": "write_file",
                                       "arguments": json.dumps({"path": "new.txt",
                                                                "content": "x"})}]},
                      {"text": "wrote it", "tool_calls": []}]
            with mock.patch.object(providers, "build", return_value=providers.MockProvider(script)):
                result = delegate_mod.run_one(entry, cfg_for(), "mock", "mock", 4)
            self.assertTrue(result["ok"], result)
            self.assertTrue((Path(entry["path"]) / "new.txt").is_file())
            self.assertFalse((root / "new.txt").exists(), "the original tree was modified")
            self.assertIn("new.txt", result["files"])

    def test_a_failing_task_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_repo(Path(d) / "repo")
            entry = delegate_mod.prepare(root, [delegate_mod.Task("t1", "x")])[0]
            with mock.patch.object(providers, "build", side_effect=RuntimeError("no route")):
                result = delegate_mod.run_one(entry, cfg_for(), None, None, 4)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "error")
        self.assertIn("no route", result["reason"])

    def test_a_destructive_command_is_refused_in_a_subagent(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_repo(Path(d) / "repo")
            (root / "keep.txt").write_text("precious")
            subprocess.run(["git", "add", "-A"], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit",
                            "-qm", "keep"], cwd=root, check=True)
            entry = delegate_mod.prepare(root, [delegate_mod.Task("t1", "clean up")])[0]
            script = [{"tool_calls": [{"id": "c", "name": "run_shell",
                                       "arguments": json.dumps({"command": "rm -rf ~"})}]},
                      {"text": "no", "tool_calls": []}]
            with mock.patch.object(providers, "build", return_value=providers.MockProvider(script)):
                delegate_mod.run_one(entry, cfg_for(), "mock", "mock", 4)
            self.assertTrue((Path(entry["path"]) / "keep.txt").exists())


class TestDelegate(unittest.TestCase):
    def test_no_tasks_is_reported(self):
        report = delegate_mod.delegate(Path(tempfile.mkdtemp()), [])
        self.assertEqual(report["summary"]["total"], 0)
        self.assertIn("no tasks", report["error"])

    def test_concurrency_is_capped(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_repo(Path(d) / "repo")
            script = [{"text": "done", "tool_calls": []}]
            with mock.patch.object(providers, "build",
                                   side_effect=lambda *a, **k: providers.MockProvider(script)):
                report = delegate_mod.delegate(root, ["a", "b", "c", "d", "e", "f"],
                                               cfg=cfg_for(), concurrency=99)
        self.assertLessEqual(report["summary"]["concurrency"], delegate_mod.MAX_CONCURRENCY)

    def test_nothing_is_merged(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_repo(Path(d) / "repo")
            script = [{"tool_calls": [{"id": "c", "name": "write_file",
                                       "arguments": json.dumps({"path": "a.txt",
                                                                "content": "rewritten"})}]},
                      {"text": "done", "tool_calls": []}]
            with mock.patch.object(providers, "build",
                                   side_effect=lambda *a, **k: providers.MockProvider(list(script))):
                report = delegate_mod.delegate(root, ["one", "two"], cfg=cfg_for())
            self.assertEqual((root / "a.txt").read_text(), "one\n",
                             "the original tree must never be written to")
            self.assertEqual(len(report["tasks"]), 2)

    def test_render_explains_that_nothing_merged(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_repo(Path(d) / "repo")
            script = [{"text": "done", "tool_calls": []}]
            with mock.patch.object(providers, "build",
                                   side_effect=lambda *a, **k: providers.MockProvider(script)):
                report = delegate_mod.delegate(root, ["a"], cfg=cfg_for())
        text = delegate_mod.render(report)
        self.assertIn("Nothing was merged", text)
        self.assertIn("samhati delegate --clean", text)

    def test_clean_removes_the_trees(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_repo(Path(d) / "repo")
            script = [{"text": "done", "tool_calls": []}]
            with mock.patch.object(providers, "build",
                                   side_effect=lambda *a, **k: providers.MockProvider(script)):
                report = delegate_mod.delegate(root, ["a"], cfg=cfg_for(), clean=True)
        self.assertTrue(report.get("cleaned"))
        for task in report["tasks"]:
            self.assertFalse(Path(task["path"]).exists())


if __name__ == "__main__":
    unittest.main()
