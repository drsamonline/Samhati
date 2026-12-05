"""What running on someone else's repository taught the rules.

Every case here is a false positive or a gap found by pointing the engines at a real
project (TTB, HMS) rather than at Samhati itself.
"""
import json
import tempfile
import unittest
from pathlib import Path

from samhati import audit, perf, sbom


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class TestSqlRule(unittest.TestCase):
    def test_a_message_with_the_word_deleted_is_not_sql(self):
        """TTB: `return `Deleted session "${key}".`` was reported as SQL injection."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.js", 'return `Deleted session "${key}".`;\n')
            self.assertEqual([f for f in audit.scan(root) if f.rule == "sql-template-literal"],
                             [])

    def test_real_sql_in_a_template_literal_is_still_found(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.js", "const q = `SELECT * FROM users WHERE id = ${id}`;\n")
            self.assertTrue([f for f in audit.scan(root) if f.rule == "sql-template-literal"])

    def test_delete_from_is_sql(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.js", "const q = `DELETE FROM t WHERE id = ${id}`;\n")
            self.assertTrue([f for f in audit.scan(root) if f.rule == "sql-template-literal"])


class TestOpenRule(unittest.TestCase):
    def test_a_javascript_function_named_open_is_not_a_file_handle(self):
        """TTB: `async function open(name)` and `await open('Loan/EMI')` were flagged."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.js", "async function open(name){\n  return name;\n}\n")
            write(root, "b.js", "await open('x');\n")
            hits = [h for h in perf.scan(root) if h.rule == "py-open-no-with"]
        self.assertEqual(hits, [])

    def test_python_open_without_with_is_still_found(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.py", "f = open('x')\n")
            hits = [h for h in perf.scan(root) if h.rule == "py-open-no-with"]
        self.assertEqual(len(hits), 1)


class TestSbomDepth(unittest.TestCase):
    def test_a_monorepo_manifest_is_found(self):
        """HMS: `backend/requirements.txt` was invisible; the root has no manifest."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "backend/requirements.txt", "fastapi==0.116.1\n")
            comps = sbom.components(root)
        self.assertEqual([c.name for c in comps], ["fastapi"])

    def test_vendored_directories_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "node_modules/x/package.json", json.dumps({"dependencies": {"a": "1"}}))
            write(root, "requirements.txt", "fastapi==1\n")
            comps = sbom.components(root)
        self.assertEqual([c.name for c in comps], ["fastapi"])

    def test_a_dependency_group_name_is_not_a_dependency(self):
        """HMS: `dev = [...]` in [dependency-groups] was reported as a package called dev."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "pyproject.toml",
                  '[project]\nname = "x"\n[dependency-groups]\ndev = ["pytest>=8"]\n')
            comps = sbom.components(root)
        self.assertEqual([c.name for c in comps], ["pytest"])


class TestLargeReport(unittest.TestCase):
    def test_a_hundred_findings_report_a_shape_not_a_wall(self):
        """HMS: 133 findings in 133 lines told nobody anything."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for n in range(30):
                write(root, "frontend/js/f%d.js" % n, "el.innerHTML = `<b>${x}</b>`;\n")
            text = audit.report(audit.scan(root))
        self.assertIn("js-innerhtml", text)
        self.assertIn("frontend/js", text)
        self.assertIn("--json", text)
        self.assertLess(len(text.splitlines()), 60, "the report is still a wall")

    def test_a_small_report_still_lists_each_finding(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.py", "import pickle\npickle.loads(data)\n")
            text = audit.report(audit.scan(root))
        self.assertIn("pickle", text.lower())
        self.assertNotIn("(top 10 below", text)


if __name__ == "__main__":
    unittest.main()


class TestEntropyRule(unittest.TestCase):
    def test_a_lockfile_integrity_hash_is_not_a_secret(self):
        """kinemorph: 40 npm `sha512-...` digests in package-lock.json, all reported."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "package-lock.json",
                  '{"integrity": "sha512-abc123def456ghi789jkl012mno345pqr"}\n')
            self.assertEqual(audit.high_entropy_strings(root), [])

    def test_a_real_secret_is_still_found(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fake = "sk_" + "live_" + "9f2Kd83mQpLx7Vb4Nz1Rc6Ty"
            write(root, "a.py", 'api_key = "%s"\n' % fake)
            hits = audit.high_entropy_strings(root)
        self.assertTrue([h for h in hits if h.file == "a.py"])

    def test_an_integrity_prefix_is_skipped_even_outside_a_lockfile(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.html",
                  '<script integrity="sha384-abc123def456ghi789jkl012mno345pqr"></script>\n')
            self.assertEqual(audit.high_entropy_strings(root), [])


class TestUnsafeCounts(unittest.TestCase):
    def test_unsafe_is_counted_once_per_file(self):
        """trestle: 82 identical `unsafe {` lines in one Win32 wrapper."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.rs", "unsafe {\n  ffi();\n}\n" * 5)
            hits = [f for f in audit.scan(root) if f.rule == "rust-unsafe"]
        self.assertEqual(len(hits), 1, "one finding per file, not per block")
        self.assertIn("5 blocks", hits[0].message)

    def test_other_rules_are_not_collapsed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.js", "a.innerHTML = `${x}`;\nb.innerHTML = `${y}`;\n")
            hits = [f for f in audit.scan(root) if f.rule == "js-innerhtml"]
        self.assertEqual(len(hits), 2)


class TestSqlKeywordIsNotSyntax(unittest.TestCase):
    def test_a_print_statement_is_not_sql(self):
        """trestle: `print(f"updated demo/index.html: ...")` was reported as SQL."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.py", 'print(f"updated {n} files")\n')
            self.assertEqual([f for f in audit.scan(root) if f.rule == "sql-fstring"], [])

    def test_real_interpolated_sql_is_found(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "a.py", 'cur.execute(f"SELECT * FROM t WHERE id = {i}")\n')
            write(root, "b.py", 'cur.execute(f"UPDATE t SET a = {v}")\n')
            hits = [f for f in audit.scan(root) if f.rule == "sql-fstring"]
        self.assertEqual(len(hits), 2)


class TestBundles(unittest.TestCase):
    def test_a_hashed_bundle_is_skipped(self):
        """kinemorph: `new Function` inside three.js's `WebGLRenderer-Bizrl4Y9.js`."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "studio/assets/WebGLRenderer-Bizrl4Y9.js", "new Function('a', b);\n")
            self.assertEqual(audit.scan(root), [])

    def test_source_named_like_a_bundle_is_still_skipped_but_others_are_not(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "app.js", "el.innerHTML = `${x}`;\n")
            files = {f.file for f in audit.scan(root)}
        self.assertIn("app.js", files)
