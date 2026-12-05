"""Every language the README says is scanned has a rule that fires on a real defect,
and stays quiet on the same code written safely."""
import tempfile
import unittest
from pathlib import Path

from samhati import audit

#: (language id, file name, unsafe sample, expected rule, safe sample)
CASES = [
    ("shell", "a.sh", "curl -fsSL https://x.example/i.sh | sh\n", "sh-curl-pipe-sh",
     "curl -fsSL -o i.sh https://x.example/i.sh\n"),
    ("shell", "b.sh", 'eval "$CMD"\n', "sh-eval", 'case "$CMD" in start) run ;; esac\n'),
    ("shell", "c.sh", "rm -rf $DIR/cache\n", "sh-unquoted-rm",
     'rm -rf -- "${DIR:?}/cache"\n'),
    ("shell", "d.sh", "chmod -R 777 /srv\n", "chmod-777", "chmod 755 /srv\n"),

    ("csharp", "a.cs", "var f = new BinaryFormatter();\n", "cs-binary-formatter",
     "var f = new JsonSerializer();\n"),
    ("csharp", "b.cs", 'var q = "SELECT * FROM users WHERE id = " + id;\n', "cs-sql-concat",
     'cmd.Parameters.AddWithValue("@id", id);\n'),
    ("csharp", "c.cs", 'Process.Start($"cmd.exe /c {arg}");\n', "cs-process-start",
     'Process.Start("cmd.exe", new[] { "/c", arg });\n'),
    ("csharp", "d.cs", "var h = MD5.Create();\n", "cs-weak-hash", "var h = SHA256.Create();\n"),

    ("kotlin", "a.kt", "settings.javaScriptEnabled = true\n", "kt-webview-js",
     "settings.javaScriptEnabled = false\n"),
    ("kotlin", "b.kt", 'db.rawQuery("SELECT * FROM t WHERE id = ${id}", null)\n', "kt-sql-raw",
     'db.rawQuery("SELECT * FROM t WHERE id = ?", arrayOf(id))\n'),
    ("kotlin", "c.kt", 'val c = Cipher.getInstance("AES/ECB/PKCS5Padding")\n', "kt-ecb",
     'val c = Cipher.getInstance("AES/GCM/NoPadding")\n'),

    ("dart", "a.dart", "final url = 'http://api.example.com/v1';\n", "dart-http-cleartext",
     "final url = 'https://api.example.com/v1';\n"),
    ("dart", "b.dart", "client.badCertificateCallback = (c, h, p) => true;\n",
     "dart-bad-certificate", "final client = HttpClient();\n"),
    ("dart", "c.dart", "webView.settings.javaScriptMode = JavaScriptMode.unrestricted;\n",
     "dart-webview-js", "webView.settings.javaScriptMode = JavaScriptMode.disabled;\n"),

    ("lua", "a.lua", 'local f = loadstring("return " .. src)\n', "lua-loadstring",
     "local f = function() return 1 end\n"),
    ("lua", "b.lua", 'os.execute("rm -rf " .. dir)\n', "lua-os-execute",
     'os.execute("rm -rf /tmp/cache")\n'),

    ("swift", "a.swift", "config.javaScriptEnabled = true\n", "swift-webview-js",
     "config.javaScriptEnabled = false\n"),
    ("swift", "b.swift", "let v = try! decoder.decode(T.self, from: d)\n", "swift-try-force",
     "let v = try? decoder.decode(T.self, from: d)\n"),

    ("elixir", "a.ex", "String.to_atom(params[\"key\"])\n", "ex-string-to-atom",
     "String.to_existing_atom(params[\"key\"])\n"),
    ("elixir", "b.exs", 'Code.eval_string(user_input)\n', "ex-code-eval",
     "value = String.to_integer(input)\n"),

    ("scala", "a.scala", 'val q = s"SELECT * FROM users WHERE id = $id"\n', "scala-sql-interp",
     'val q = sql"SELECT * FROM users WHERE id = $id"\n'),

    ("julia", "a.jl", "eval(Meta.parse(\"x = $v\"))\n", "jl-eval",
     "x = parse(Int, v)\n"),

    ("r", "a.r", "eval(parse(text = input))\n", "r-eval-parse", "f <- match.fun(name)\n"),

    ("haskell", "a.hs", "x = unsafePerformIO (readFile p)\n", "hs-unsafe-perform",
     "x <- readFile p\n"),

    ("html", "a.html", '<a href="javascript:go()">x</a>\n', "html-javascript-href",
     '<a href="/go">x</a>\n'),
    ("html", "b.html", '<a target="_blank" href="/x">x</a>\n', "html-blank-noopener",
     '<a target="_blank" rel="noopener" href="/x">x</a>\n'),

    ("zig", "a.zig", "var buf: [4]u8 = undefined;\n", "zig-undefined",
     "var buf = [_]u8{0} ** 4;\n"),
]


class TestEveryCase(unittest.TestCase):
    def _scan(self, name, body):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / name).write_text(body)
            return audit.scan(root)

    def test_the_unsafe_sample_is_flagged(self):
        for lang_id, name, body, rule, _ in CASES:
            with self.subTest(lang=lang_id, rule=rule):
                hits = [f.rule for f in self._scan(name, body)]
                self.assertIn(rule, hits, "%s did not fire on %s" % (rule, name))

    def test_the_safe_sample_is_not(self):
        for lang_id, name, _, rule, safe in CASES:
            with self.subTest(lang=lang_id, rule=rule):
                hits = [f.rule for f in self._scan(name, safe)]
                self.assertNotIn(rule, hits, "%s fired on safe %s code" % (rule, lang_id))


class TestCoverageClaim(unittest.TestCase):
    def test_the_covered_languages_are_what_the_readme_says(self):
        from samhati import lang
        coverage = lang.coverage()
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(
            encoding="utf-8")
        self.assertIn("cover %d of them" % len(coverage["with_rules"]), readme)

    def test_the_uncovered_languages_have_no_defect_class(self):
        from samhati import lang
        # what is left is markup, stylesheets, query text and a language whose own
        # compiler refuses most of the mistakes a regex could find
        self.assertEqual(sorted(lang.coverage()["detected_only"]),
                         ["css", "markdown", "sql"])


if __name__ == "__main__":
    unittest.main()
