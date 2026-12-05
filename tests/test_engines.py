"""The three engines: languages, diagnostics, security, performance, impact."""
import json
import tempfile
import unittest
from pathlib import Path

from samhati import audit, diagnostics, impact, lang, perf


def write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


class TestLanguages(unittest.TestCase):
    def test_detects_a_polyglot_repo(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "pyproject.toml", "[project]\nname='x'\n")
            write(root, "a.py", "x = 1\n")
            write(root, "Cargo.toml", "[package]\nname='y'\n")
            write(root, "src/main.rs", "fn main() {}\n")
            write(root, "go.mod", "module m\n")
            write(root, "main.go", "package main\n")
            found = lang.detect(root)
            for expected in ("python", "rust", "go"):
                self.assertIn(expected, found)

    def test_extension_mapping(self):
        for path, expected in [("a.py", "python"), ("a.ts", "typescript"), ("a.tsx", "typescript"),
                               ("a.rs", "rust"), ("a.go", "go"), ("a.kt", "kotlin"),
                               ("a.swift", "swift"), ("a.dart", "dart"), ("a.ex", "elixir"),
                               ("a.zig", "zig"), ("a.php", "php"), ("a.rb", "ruby"),
                               ("a.cs", "csharp"), ("a.cpp", "cpp"), ("a.c", "c")]:
            self.assertEqual(lang.lang_of(path), expected, path)

    def test_every_language_declares_the_fields_we_use(self):
        for lid, spec in lang.LANGS.items():
            for key in ("name", "ext", "markers", "test", "lint", "format", "build",
                        "comment", "symbols", "imports"):
                self.assertIn(key, spec, "%s missing %s" % (lid, key))
            self.assertTrue(spec["ext"], lid)
            self.assertTrue(spec["symbols"], lid)

    def test_command_is_none_when_no_marker(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(lang.command(Path(d), "test"))


class TestDiagnostics(unittest.TestCase):
    def test_gcc(self):
        out = "src/a.c:12:5: error: 'x' undeclared\nsrc/a.c:13:1: warning: unused variable"
        d = diagnostics.parse(out)
        self.assertEqual(len(d), 2)
        self.assertEqual(d[0].file, "src/a.c")
        self.assertEqual(d[0].line, 12)
        self.assertEqual(d[0].severity, "error")
        self.assertEqual(d[1].severity, "warning")

    def test_rust_two_line_form(self):
        out = "error[E0308]: mismatched types\n  --> src/main.rs:5:9\n  |\n5 |     let x: i32 = \"a\";"
        d = diagnostics.parse(out)
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0].code, "E0308")
        self.assertEqual(d[0].file, "src/main.rs")
        self.assertEqual(d[0].line, 5)

    def test_typescript(self):
        d = diagnostics.parse("src/app.ts(10,3): error TS2322: Type 'string' is not assignable")
        self.assertEqual(d[0].file, "src/app.ts")
        self.assertEqual(d[0].code, "TS2322")
        self.assertEqual(d[0].col, 3)

    def test_ruff(self):
        d = diagnostics.parse("app/main.py:7:1: F401 'os' imported but unused")
        self.assertEqual(d[0].code, "F401")
        self.assertEqual(d[0].line, 7)

    def test_pytest_failure(self):
        d = diagnostics.parse("FAILED tests/test_a.py::test_one - AssertionError: 1 != 2")
        self.assertEqual(d[0].file, "tests/test_a.py")
        self.assertEqual(d[0].code, "test_one")

    def test_python_traceback(self):
        out = ('Traceback (most recent call last):\n  File "app/x.py", line 42, in run\n'
               '    boom()\nValueError: bad input')
        d = diagnostics.parse(out)
        self.assertEqual(d[0].file, "app/x.py")
        self.assertEqual(d[0].line, 42)
        self.assertIn("ValueError", d[0].message)

    def test_go(self):
        d = diagnostics.parse("./main.go:9:2: undefined: foo")
        self.assertEqual(d[0].file, "main.go")
        self.assertEqual(d[0].line, 9)

    def test_javac(self):
        d = diagnostics.parse("src/A.java:4: error: ';' expected")
        self.assertEqual(d[0].file, "src/A.java")
        self.assertEqual(d[0].severity, "error")

    def test_eslint_block(self):
        out = "/repo/src/a.js\n  3:7  error  'x' is not defined  no-undef\n\n✖ 1 problem"
        d = diagnostics.parse(out)
        self.assertEqual(d[0].file, "/repo/src/a.js")
        self.assertEqual(d[0].code, "no-undef")

    def test_duplicates_collapse_and_compress(self):
        # 14 lines, one code: one problem at 14 places, not fourteen problems
        out = "\n".join("a.py:%d:1: E501 line too long" % n for n in range(1, 15))
        d = diagnostics.parse(out)
        self.assertEqual(len(d), 14)
        text = diagnostics.compress(d)
        self.assertIn("E501", text)
        self.assertIn("x14", text)

    def test_compress_is_short(self):
        out = "\n".join("f%d.py:%d:1: E100 thing %d" % (i, i, i) for i in range(200))
        text = diagnostics.compress(diagnostics.parse(out), limit=10)
        self.assertLess(len(text.splitlines()), 20)

    def test_compress_quotes_the_source_line(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.py", "x = 1\ny = undefined_name\n")
            diags = diagnostics.parse("a.py:2:1: F821 undefined name", root)
            text = diagnostics.compress(diags, context=1, root=root)
            self.assertIn("undefined_name", text)

    def test_repairs(self):
        text, applied = diagnostics.repair_text("a  \r\nb  \n")
        self.assertEqual(text, "a\nb\n")
        self.assertIn("trailing-whitespace", applied)
        self.assertIn("mixed-line-endings", applied)

    def test_repair_is_idempotent(self):
        once, _ = diagnostics.repair_text("x = 1\n")
        twice, applied = diagnostics.repair_text(once)
        self.assertEqual(once, twice)
        self.assertEqual(applied, [])

    def test_autofix_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = write(root, "a.py", "x = 1   \n")
            before = f.read_text()
            diagnostics.autofix(root, dry_run=True)
            self.assertEqual(f.read_text(), before)


class TestSecurity(unittest.TestCase):
    def scan(self, files):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for rel, text in files.items():
                write(root, rel, text)
            return audit.scan(root)

    def rules(self, files):
        return {f.rule for f in self.scan(files)}

    def test_shell_true(self):
        self.assertIn("py-shell-true", self.rules({"a.py": "subprocess.run(c, shell=True)\n"}))

    def test_a_method_named_eval_is_not_a_call(self):
        """`def eval(self, node)` is a name, not arbitrary code execution."""
        found = self.rules({"a.py": "def eval(self, node):\n    return node\n"})
        self.assertNotIn("py-eval", found)
        found = self.rules({"a.py": "def f(x):\n    return eval(x)\n"})
        self.assertIn("py-eval", found)

    def test_eval_and_pickle(self):
        found = self.rules({"a.py": "eval(x)\npickle.loads(b)\n"})
        self.assertIn("py-eval", found)
        self.assertIn("py-pickle", found)

    def test_sql_injection_python(self):
        found = self.rules({"a.py": 'q = f"SELECT * FROM u WHERE id={uid}"\n'})
        self.assertIn("sql-fstring", found)

    def test_sql_injection_js(self):
        found = self.rules({"a.js": "const q = `SELECT * FROM u WHERE id=${id}`;\n"})
        self.assertIn("sql-template-literal", found)

    def test_innerhtml(self):
        self.assertIn("js-innerhtml", self.rules({"a.js": "el.innerHTML = userInput;\n"}))

    def test_hardcoded_secret(self):
        self.assertIn("secret-assignment",
                      self.rules({"a.py": 'api_key = "a8f5f167f44f4964e6c998dee827110c"\n'}))

    def test_placeholder_is_not_a_secret(self):
        found = self.rules({"a.py": 'api_key = "your-key-here"\npassword = "changeme"\n'})
        self.assertNotIn("secret-assignment", found)

    def test_private_key_file(self):
        found = self.rules({"id_rsa": "-----BEGIN RSA PRIVATE KEY-----\nabc\n"})
        self.assertIn("secret-file", found)

    def test_weak_hash_and_tls(self):
        found = self.rules({"a.py": "h = hashlib.md5(password)\n"
                                    "r = requests.get(u, verify=False)\n"})
        self.assertIn("py-weak-hash", found)
        self.assertIn("py-tls-verify-off", found)

    def test_md5_as_a_fingerprint_is_not_a_finding(self):
        """MD5 for a file digest is standard; it is broken for credentials."""
        found = self.rules({"a.py": "h = hashlib.md5(data).hexdigest()\n"})
        self.assertNotIn("py-weak-hash", found)
        found = self.rules({"a.py": "token = hashlib.sha1(x).hexdigest()\n"})
        self.assertIn("py-weak-hash", found)

    def test_c_buffer_overflow(self):
        self.assertIn("c-unsafe-string", self.rules({"a.c": "strcpy(dst, src);\n"}))

    def test_go_insecure_tls(self):
        self.assertIn("go-tls-insecure",
                      self.rules({"a.go": "cfg := &tls.Config{InsecureSkipVerify: true}\n"}))

    def test_language_scoping(self):
        # py-eval must not fire on a Go file
        found = self.rules({"a.go": "func f() { eval(x) }\n"})
        self.assertNotIn("py-eval", found)

    def test_secret_is_masked_in_the_report(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.py", 'token = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"\n')
            findings = audit.scan(root)
            text = audit.report(findings)
            self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz0123456789", text)

    def test_gate_and_clean_repo(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "ok.py", "def add(a, b):\n    return a + b\n")
            self.assertEqual(audit.scan(root), [])
            self.assertFalse(audit.gate([], "high"))

    def test_suppression_survives_a_multi_line_reason(self):
        """`# samhati:ignore` must cover the next code line even with comment lines between."""
        found = self.rules({"a.py": "# samhati:ignore py-eval — the input is a literal\n"
                                    "# explained over two lines\n"
                                    "eval('1+1')\n"
                                    "eval(user)\n"})
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.py", "# samhati:ignore py-eval — the input is a literal\n"
                                "# explained over two lines\n"
                                "eval('1+1')\n"
                                "eval(user)\n")
            hits = [f for f in audit.scan(root) if f.rule == "py-eval"]
        self.assertEqual(len(hits), 1, "only the unsuppressed line should be reported")
        self.assertEqual(hits[0].line, 4)

    def test_gate_fails_on_high(self):
        findings = self.scan({"a.py": "eval(x)\n"})
        self.assertTrue(audit.gate(findings, "high"))

    def test_entropy_finder(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.py", 'SECRET = "Zx9Kq2Lm7Pw4Rt8Vb3Nc6Hd1Jf5Gs0"\n')
            self.assertTrue(audit.high_entropy_strings(root))


class TestPerformance(unittest.TestCase):
    def smells(self, files):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for rel, text in files.items():
                write(root, rel, text)
            return perf.scan(root)

    def rules(self, files):
        return {s.rule for s in self.smells(files)}

    def test_string_concat_in_loop(self):
        self.assertIn("py-string-concat", self.rules({"a.py": "for x in xs:\n    out += 'a'\n"}))

    def test_same_line_outside_a_loop_is_fine(self):
        self.assertNotIn("py-string-concat", self.rules({"a.py": "out += 'a'\n"}))

    def test_n_plus_one(self):
        code = "for u in users:\n    posts = db.filter(user=u)\n"
        self.assertIn("py-orm-loop", self.rules({"a.py": code}))

    def test_membership_on_a_list(self):
        code = "allowed = [1, 2, 3]\nfor x in xs:\n    if x in allowed:\n        pass\n"
        self.assertIn("py-in-list", self.rules({"a.py": code}))

    def test_range_len(self):
        self.assertIn("py-range-len", self.rules({"a.py": "for i in range(len(xs)):\n    pass\n"}))

    def test_nested_loop(self):
        code = "for a in xs:\n    for b in ys:\n        pass\n"
        self.assertIn("nested-loop", self.rules({"a.py": code}))

    def test_js_await_in_loop(self):
        code = "for (const id of ids) {\n  await fetch(id);\n}\n"
        found = self.rules({"a.js": code})
        self.assertTrue({"js-await-loop", "js-fetch-loop"} & found)

    def test_go_concat(self):
        code = "for _, s := range xs {\n\tout += s\n}\n"
        self.assertIn("go-string-concat", self.rules({"a.go": code}))

    def test_clean_code_has_no_smells(self):
        self.assertEqual(self.smells({"a.py": "def add(a, b):\n    return a + b\n"}), [])

    def test_bench_measures(self):
        with tempfile.TemporaryDirectory() as d:
            result = perf.bench("python3 -c 'pass'", Path(d), runs=2)
            self.assertTrue(result["ok"])
            self.assertGreater(result["median_s"], 0)
            self.assertIn("runs", result)

    def test_bench_saves_and_compares_baseline(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            first = perf.bench("python3 -c 'pass'", root, runs=2)
            perf.save_baseline(first, root)
            second = perf.bench("python3 -c 'pass'", root, runs=2)
            self.assertIn("verdict", second)
            self.assertIn(second["verdict"], ("faster", "slower", "unchanged"))


class TestImpact(unittest.TestCase):
    def test_graph_and_dependents(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "app/__init__.py", "")
            write(root, "app/core.py", "def f():\n    return 1\n")
            write(root, "app/api.py", "from app.core import f\n")
            write(root, "app/main.py", "from app.api import g\n")
            write(root, "tests/test_core.py", "from app.core import f\n")
            graph = impact.build_graph(root)
            self.assertIn("app/core.py", graph)
            deps = impact.dependents(graph, ["app/core.py"])
            self.assertIn("app/api.py", deps)
            self.assertIn("app/main.py", deps)
            tests = impact.affected_tests(graph, ["app/core.py"])
            self.assertIn("tests/test_core.py", tests)

    def test_js_relative_imports(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "src/util.js", "export const a = 1;\n")
            write(root, "src/app.js", "import { a } from './util';\n")
            write(root, "src/app.test.js", "import { a } from './app';\n")
            graph = impact.build_graph(root)
            self.assertIn("src/util.js", graph["src/app.js"])
            self.assertIn("src/app.test.js", impact.affected_tests(graph, ["src/util.js"]))

    def test_future_import_does_not_swallow_the_file(self):
        """Regression: a greedy \s in the from-import regex made one line eat the
        whole file, producing a graph with a single edge."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "pkg/__init__.py", "")
            write(root, "pkg/core.py", "x = 1\n")
            write(root, "pkg/use.py",
                  "from __future__ import annotations\n\nfrom . import core\n")
            graph = impact.build_graph(root)
            self.assertIn("pkg/core.py", graph["pkg/use.py"])

    def test_aliased_and_relative_imports(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "pkg/__init__.py", "")
            write(root, "pkg/risk.py", "y = 2\n")
            write(root, "pkg/gates.py", "from .risk import y\n")
            write(root, "pkg/tools.py", "from . import risk as risk_mod\n")
            graph = impact.build_graph(root)
            self.assertIn("pkg/risk.py", graph["pkg/gates.py"])
            self.assertIn("pkg/risk.py", graph["pkg/tools.py"])

    def test_plan_is_readable(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.py", "x = 1\n")
            write(root, "tests/test_a.py", "from a import x\n")
            text = impact.plan(root, ["a.py"])
            self.assertIn("Editing: a.py", text)
            self.assertIn("test_a.py", text)


if __name__ == "__main__":
    unittest.main()
