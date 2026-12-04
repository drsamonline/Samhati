"""Gates, tools, context, skills and providers."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from samhati import context, gates, providers, session as session_mod, skills as skills_mod
from samhati import tools as tools_mod
from samhati.undo import UndoLog


def ctx_for(root, perms=None, prompter=None, allow_outside=False):
    p = {"read": "allow", "write": "allow", "exec": "allow", "destructive": "deny"}
    p.update(perms or {})
    gate = gates.Gate(p, prompter=prompter)
    sess = session_mod.Session(root=root / ".samhati")
    undo = UndoLog(root / ".samhati" / "undo", sess.id)
    return tools_mod.ToolContext(root=root, gate=gate, undo=undo, session=sess,
                                 index=context.RepoIndex(root), skills=skills_mod.SkillLibrary([]),
                                 allow_outside=allow_outside)


class TestGates(unittest.TestCase):
    def test_destructive_denied_by_default(self):
        g = gates.Gate({}, prompter=None)
        with self.assertRaises(gates.Denied):
            g.check("destructive", "drop the database")

    def test_catastrophic_refused_even_when_exec_allowed(self):
        g = gates.Gate({"exec": "allow"}, prompter=None)
        with self.assertRaises(gates.Denied) as cm:
            g.check("exec", "rm -rf ~", {"command": "rm -rf ~"})
        self.assertIn("catastrophic", str(cm.exception))

    def test_confirm_level_escalates_to_a_question(self):
        asked = []

        def prompter(q, default):
            asked.append(q)
            return False

        g = gates.Gate({"exec": "allow"}, prompter=prompter)
        with self.assertRaises(gates.Denied):
            g.check("exec", "shred x", {"command": "shred x"})
        self.assertTrue(asked)

    def test_safe_command_runs_without_a_question(self):
        g = gates.Gate({"exec": "allow"}, prompter=None)
        self.assertTrue(g.check("exec", "ls", {"command": "ls"}))

    def test_no_prompter_means_ask_becomes_deny(self):
        g = gates.Gate({"exec": "ask"}, prompter=None)
        with self.assertRaises(gates.Denied):
            g.check("exec", "make deploy", {"command": "make deploy"})


class TestTools(unittest.TestCase):
    def test_read_write_edit_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            c = ctx_for(root)
            reg = tools_mod.Registry()
            self.assertIn("wrote", reg.execute("write_file", {"path": "a.txt", "content": "one\ntwo\n"}, c))
            self.assertIn("two", reg.execute("read_file", {"path": "a.txt"}, c))
            self.assertIn("edited", reg.execute("edit_file",
                                                {"path": "a.txt", "old_string": "two", "new_string": "three"}, c))
            self.assertEqual((root / "a.txt").read_text(), "one\nthree\n")

    def test_edit_requires_exact_match(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            c = ctx_for(root)
            (root / "a.txt").write_text("hello")
            reg = tools_mod.Registry()
            out = reg.execute("edit_file", {"path": "a.txt", "old_string": "nope", "new_string": "x"}, c)
            self.assertIn("not found", out)

    def test_ambiguous_edit_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            c = ctx_for(root)
            (root / "a.txt").write_text("x\nx\n")
            reg = tools_mod.Registry()
            out = reg.execute("edit_file", {"path": "a.txt", "old_string": "x", "new_string": "y"}, c)
            self.assertIn("appears 2 times", out)

    def test_path_escape_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            c = ctx_for(root)
            reg = tools_mod.Registry()
            out = reg.execute("read_file", {"path": "../outside.txt"}, c)
            self.assertIn("escapes the project root", out)

    def test_unknown_tool_suggests(self):
        with tempfile.TemporaryDirectory() as d:
            c = ctx_for(Path(d))
            out = tools_mod.Registry().execute("read_fil", {"path": "x"}, c)
            self.assertIn("unknown tool", out)
            self.assertIn("read_file", out)

    def test_grep_and_glob(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.py").write_text("def hello():\n    pass\n")
            (root / "b.js").write_text("function hello() {}\n")
            c = ctx_for(root)
            reg = tools_mod.Registry()
            self.assertIn("a.py", reg.execute("glob", {"pattern": "*.py"}, c))
            out = reg.execute("grep", {"pattern": "hello"}, c)
            self.assertIn("a.py:1", out)
            self.assertIn("b.js:1", out)

    def test_shell_denied_for_destructive(self):
        with tempfile.TemporaryDirectory() as d:
            c = ctx_for(Path(d))
            out = tools_mod.Registry().execute("run_shell", {"command": "rm -rf /"}, c)
            self.assertIn("DENIED", out)

    def test_tool_error_never_raises(self):
        with tempfile.TemporaryDirectory() as d:
            c = ctx_for(Path(d))
            out = tools_mod.Registry().execute("read_file", {}, c)   # missing required arg
            self.assertTrue(out.startswith("ERROR"))


class TestContext(unittest.TestCase):
    def test_index_and_search(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "auth.py").write_text("def authenticate_user(token):\n    return token\n")
            (root / "style.css").write_text("body { color: red; }\n")
            idx = context.RepoIndex(root).build()
            hits = idx.search("authenticate token")
            self.assertTrue(hits)
            self.assertEqual(hits[0]["path"], "auth.py")
            self.assertIn("authenticate_user", idx.outline())

    def test_ignores_vendor_dirs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "node_modules").mkdir()
            (root / "node_modules" / "x.js").write_text("junk")
            (root / "app.js").write_text("real")
            idx = context.RepoIndex(root).build()
            self.assertNotIn("node_modules/x.js", idx.files)

    def test_compact_fits_budget(self):
        msgs = [{"role": "system", "content": "s" * 100}]
        msgs += [{"role": "tool", "content": "x" * 5000} for _ in range(20)]
        msgs.append({"role": "user", "content": "last"})
        out, saved = context.compact(msgs, budget_tokens=500)
        self.assertGreater(saved, 0)
        self.assertEqual(out[0]["role"], "system")
        self.assertEqual(out[-1]["content"], "last")


class TestPackaging(unittest.TestCase):
    """The wheel dropped samhati/vendor once. These tests are the guard."""

    def test_subpackages_import(self):
        import samhati.vendor
        from samhati.vendor import RotatingLedger, mask_cmd, mask_record, utf8_console
        self.assertTrue(callable(mask_cmd))
        self.assertTrue(callable(mask_record))
        self.assertTrue(callable(utf8_console))
        self.assertTrue(RotatingLedger)

    def test_package_discovery_is_automatic(self):
        import pathlib
        pyproject = pathlib.Path(__file__).resolve().parent.parent / "pyproject.toml"
        text = pyproject.read_text()
        self.assertIn("[tool.setuptools.packages.find]", text,
                      "a hand-written package list silently drops subpackages")
        self.assertIn('include = ["samhati*"]', text)

    def test_shipped_skills_are_inside_the_package(self):
        import pathlib
        data = pathlib.Path(__file__).resolve().parent.parent / "samhati" / "data"
        for name in ("samhati", "reverse-engineer", "design-system"):
            self.assertTrue((data / "skills" / name / "SKILL.md").is_file(), name)


class TestSkills(unittest.TestCase):
    def test_frontmatter_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sd = root / "skills" / "pdf"
            sd.mkdir(parents=True)
            (sd / "SKILL.md").write_text(
                "---\nname: pdf\ndescription: Work with PDFs.\nlicense: MIT\n"
                "allowed-tools: [read_file, run_shell]\n---\n# Steps\nDo the thing.\n")
            lib = skills_mod.SkillLibrary([root / "skills"])
            self.assertIn("pdf", lib.skills)
            self.assertEqual(lib.skills["pdf"].description, "Work with PDFs.")
            self.assertEqual(lib.skills["pdf"].allowed_tools, ["read_file", "run_shell"])
            self.assertIn("Do the thing", lib.load("pdf").body)
            self.assertIn("pdf:", lib.index())

    def test_missing_skill_is_none(self):
        self.assertIsNone(skills_mod.SkillLibrary([]).load("nope"))


class TestProviders(unittest.TestCase):
    def _spec(self, kind):
        return {"id": "t", "kind": kind, "base_url": "https://x/v1", "api_key": "k", "model": "m"}

    def test_openai_shape(self):
        fake = {"choices": [{"message": {"content": "hi", "tool_calls": [
            {"id": "c1", "function": {"name": "read_file", "arguments": "{\"path\":\"a\"}"}}]}}],
            "usage": {"total_tokens": 5}, "model": "m"}
        with mock.patch.object(providers, "_post", return_value=fake):
            r = providers.build(self._spec("openai")).chat([{"role": "user", "content": "x"}])
        self.assertEqual(r["text"], "hi")
        self.assertEqual(r["tool_calls"][0]["name"], "read_file")

    def test_anthropic_translation(self):
        captured = {}

        def fake_post(url, payload, headers, timeout=120):
            captured["payload"] = payload
            captured["headers"] = headers
            return {"content": [{"type": "text", "text": "ok"},
                                {"type": "tool_use", "id": "t1", "name": "grep", "input": {"pattern": "x"}}],
                    "model": "m"}

        msgs = [{"role": "system", "content": "sys"},
                {"role": "user", "content": "q"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "t1", "name": "grep", "arguments": "{\"pattern\":\"x\"}"}]},
                {"role": "tool", "tool_call_id": "t1", "content": "res"}]
        with mock.patch.object(providers, "_post", side_effect=fake_post):
            r = providers.build(self._spec("anthropic")).chat(msgs, tools=[{"name": "grep",
                                                                          "parameters": {"type": "object"}}])
        self.assertEqual(captured["payload"]["system"], "sys")
        self.assertEqual(captured["headers"]["anthropic-version"], "2023-06-01")
        self.assertEqual(r["tool_calls"][0]["name"], "grep")

    def test_gemini_translation(self):
        captured = {}

        def fake_post(url, payload, headers, timeout=120):
            captured["url"] = url
            captured["payload"] = payload
            return {"candidates": [{"content": {"parts": [
                {"text": "hello"},
                {"functionCall": {"name": "ls", "args": {"path": "."}}}]}}]}

        with mock.patch.object(providers, "_post", side_effect=fake_post):
            r = providers.build(self._spec("gemini")).chat([{"role": "user", "content": "hi"}],
                                                           tools=[{"name": "ls", "parameters": {}}])
        self.assertIn("generateContent", captured["url"])
        self.assertIn("functionDeclarations", captured["payload"]["tools"][0])
        self.assertEqual(r["tool_calls"][0]["name"], "ls")

    def test_401_is_not_retried(self):
        p = providers.build(self._spec("openai"))
        calls = []

        def boom(*a, **k):
            calls.append(1)
            raise providers.ProviderError("bad key", status=401, retryable=False)

        with mock.patch.object(p, "_chat", side_effect=boom):
            with self.assertRaises(providers.ProviderError):
                p.chat([{"role": "user", "content": "x"}])
        self.assertEqual(len(calls), 1)

    def test_mock_provider_scripts(self):
        p = providers.MockProvider([{"text": "a"}, {"text": "b"}])
        self.assertEqual(p.chat([])["text"], "a")
        self.assertEqual(p.chat([])["text"], "b")


if __name__ == "__main__":
    unittest.main()
