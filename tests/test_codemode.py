"""Code mode: the restriction is the test.

Every refusal here is a claim about what a program cannot do. If one of them stops
holding, the interpreter is unsafe, not merely wrong.
"""
import tempfile
import unittest
from pathlib import Path

from samhati import codemode


def tools(root=None):
    """A tiny tool surface, so a program has something real to call."""
    calls = []

    def read_file(path):
        calls.append(path)
        p = Path(root or ".") / path
        return p.read_text(encoding="utf-8", errors="replace")

    def list_files(prefix=""):
        calls.append("list:" + prefix)
        base = Path(root or ".")
        return sorted(p.name for p in base.iterdir() if p.name.startswith(prefix))

    read_file.calls = calls
    return {"read_file": read_file, "list_files": list_files}


class TestExecution(unittest.TestCase):
    def test_a_loop_over_tools(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name in ("a.txt", "b.txt"):
                (root / name).write_text(name.upper())
            result = codemode.run(
                'for name in list_files(""):\n'
                '    print(name, read_file(name).strip())\n',
                tools(root))
        self.assertTrue(result["ok"], result)
        self.assertIn("a.txt A.TXT", result["output"])
        self.assertEqual(result["calls"].count("read_file"), 2)

    def test_variables_and_expressions(self):
        result = codemode.run("x = 2 + 3\nprint(x * 2)\nprint(sorted([3,1,2]))\n", {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["output"], "10\n[1, 2, 3]")

    def test_comprehension_and_fstring(self):
        result = codemode.run('names = ["a", "bb"]\nprint(", ".join(f"{n}:{len(n)}" for n in names))\n', {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["output"], "a:1, bb:2")

    def test_dict_and_membership(self):
        result = codemode.run('d = {"a": 1}\nprint("a" in d, d.get("b", 0))\n', {})
        self.assertEqual(result["output"], "True 0")

    def test_if_and_while_are_bounded(self):
        result = codemode.run("n = 0\nwhile n < 3:\n    n = n + 1\nprint(n)\n", {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["output"], "3")

    def test_string_methods_are_allowed(self):
        result = codemode.run('print("A,B".lower().split(","))\n', {})
        self.assertEqual(result["output"], "['a', 'b']")

    def test_tool_error_propagates(self):
        def boom(path):
            raise ValueError("no such file")
        result = codemode.run('read_file("x")', {"read_file": boom})
        self.assertFalse(result["ok"])
        self.assertIn("no such file", result["error"])


class TestRefusals(unittest.TestCase):
    """Each of these is a safety claim. They must all hold."""

    def assertRefused(self, program, needle=""):
        result = codemode.run(program, tools())
        self.assertFalse(result["ok"], program)
        self.assertEqual(result["kind"], "refused", result)
        if needle:
            self.assertIn(needle, result["error"])

    def test_import_is_refused(self):
        self.assertRefused("import os\nprint(os.listdir('.'))", "no imports")

    def test_from_import_is_refused(self):
        self.assertRefused("from os import system", "no imports")

    def test_open_is_not_in_scope(self):
        result = codemode.run("print(open('/etc/passwd').read())", tools())
        self.assertFalse(result["ok"])
        self.assertIn("not defined", result["error"])

    def test_eval_is_not_in_scope(self):
        result = codemode.run("print(eval('1+1'))", tools())
        self.assertFalse(result["ok"])
        self.assertIn("not defined", result["error"])

    def test_class_definition_is_refused(self):
        self.assertRefused("class X:\n    pass", "no classes")

    def test_function_definition_is_refused(self):
        self.assertRefused("def f():\n    return 1", "no function definitions")

    def test_try_is_refused(self):
        self.assertRefused("try:\n    x = 1\nexcept:\n    pass", "no try/except")

    def test_with_is_refused(self):
        self.assertRefused("with x:\n    pass", "no with")

    def test_dunder_attribute_is_refused(self):
        self.assertRefused('x = "a"\nprint(x.__class__)', "private")

    def test_dunder_name_is_refused(self):
        self.assertRefused("print(__builtins__)", "private")

    def test_unsafe_attribute_is_refused(self):
        result = codemode.run('x = "a"\nprint(x.encode("utf-8"))', tools())
        self.assertFalse(result["ok"])
        self.assertIn("not available", result["error"])

    def test_attribute_on_an_unknown_object_is_refused(self):
        result = codemode.run('d = {"a": 1}\nprint(d.__class__)', tools())
        self.assertFalse(result["ok"])

    def test_an_import_nested_in_refused_syntax_is_still_refused(self):
        """Whichever node the checker meets first, the program does not run."""
        result = codemode.run("def f():\n    import os", tools())
        self.assertFalse(result["ok"])
        self.assertEqual(result["kind"], "refused")
        self.assertTrue("import" in result["error"] or "function" in result["error"],
                        result["error"])


class TestBudgets(unittest.TestCase):
    def test_an_endless_while_is_stopped(self):
        result = codemode.run("while True:\n    pass", {}, {"max_steps": 500})
        self.assertFalse(result["ok"])
        self.assertEqual(result["kind"], "budget")
        self.assertIn("budget", result["error"])

    def test_a_huge_loop_is_stopped(self):
        result = codemode.run("for i in range(100000):\n    x = i", {}, {"max_steps": 500})
        self.assertFalse(result["ok"])
        self.assertEqual(result["kind"], "budget")

    def test_too_many_tool_calls_are_stopped(self):
        calls = {"n": 0}

        def ping():
            calls["n"] += 1
            return "pong"

        result = codemode.run("for i in range(50):\n    ping()", {"ping": ping},
                              {"max_calls": 5})
        self.assertFalse(result["ok"])
        self.assertIn("tool-call budget", result["error"])
        self.assertLessEqual(calls["n"], 5)

    def test_output_is_capped(self):
        result = codemode.run('for i in range(1000):\n    print("x" * 100)',
                              {}, {"max_output": 500})
        self.assertFalse(result["ok"])
        self.assertIn("output budget", result["error"])

    def test_a_huge_program_is_refused(self):
        result = codemode.run("x = 1\n" * 10000, {})
        self.assertFalse(result["ok"])
        self.assertIn("larger than", result["error"])

    def test_a_syntax_error_is_reported_with_a_line(self):
        result = codemode.run("def (", {})
        self.assertFalse(result["ok"])
        self.assertIn("syntax error", result["error"])


class TestToolBinding(unittest.TestCase):
    """Tools return strings for a model; a program needs values."""

    def _ctx(self, root):
        from samhati import gates, session as session_mod, skills as skills_mod, tools as tools_mod
        from samhati.undo import UndoLog
        sess = session_mod.Session(root=root / ".samhati")
        ctx = tools_mod.ToolContext(root=root, gate=gates.Gate({}, prompter=None),
                                    undo=UndoLog(root / ".samhati"), session=sess,
                                    skills=skills_mod.SkillLibrary([]))
        ctx.registry = tools_mod.Registry()
        return ctx

    def test_positional_and_keyword_both_bind(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.txt").write_text("hello\n")
            ctx = self._ctx(root)
            bound = __import__("samhati.tools", fromlist=["bind_tool"]).bind_tool(
                ctx.registry.tools["read_file"], ctx)
            self.assertIn("hello", bound("a.txt"))
            self.assertIn("hello", bound(path="a.txt"))

    def test_a_line_oriented_tool_returns_a_list(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name in ("a.txt", "b.txt"):
                (root / name).write_text("x")
            ctx = self._ctx(root)
            bound = __import__("samhati.tools", fromlist=["bind_tool"]).bind_tool(
                ctx.registry.tools["glob"], ctx)
            result = bound("*")
            self.assertIsInstance(result, list)
            self.assertIn("a.txt", result)

    def test_read_file_stays_a_string(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.txt").write_text("one\ntwo\n")
            ctx = self._ctx(root)
            bound = __import__("samhati.tools", fromlist=["bind_tool"]).bind_tool(
                ctx.registry.tools["read_file"], ctx)
            self.assertIsInstance(bound("a.txt"), str)

    def test_an_error_is_one_item_not_characters(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ctx = self._ctx(root)
            bound = __import__("samhati.tools", fromlist=["bind_tool"]).bind_tool(
                ctx.registry.tools["read_file"], ctx)
            result = bound("missing.txt")
            self.assertIsInstance(result, str)
            self.assertTrue(result.startswith("ERROR"))


class TestSurface(unittest.TestCase):
    def test_unknown_tool_name_lists_the_tools(self):
        result = codemode.run("nope()", tools())
        self.assertFalse(result["ok"])
        self.assertIn("read_file", result["error"])

    def test_render_shows_output_and_calls(self):
        result = codemode.run('print("hi")', {})
        text = codemode.render(result)
        self.assertIn("hi", text)

    def test_render_shows_the_refusal(self):
        text = codemode.render(codemode.run("import os", {}))
        self.assertIn("refused", text)
        self.assertIn("no imports", text)

    def test_allowlist_and_refusals_do_not_overlap(self):
        overlap = codemode.ALLOWED_NODES & set(codemode.REFUSED_NODES)
        self.assertEqual(overlap, set(), "a node cannot be both allowed and refused")

    def test_every_refused_node_has_a_reason(self):
        for name, reason in codemode.REFUSED_NODES.items():
            self.assertTrue(reason, name)


if __name__ == "__main__":
    unittest.main()
