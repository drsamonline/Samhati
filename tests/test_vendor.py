"""The code taken from pico, and the catalogue. Each test names the behaviour it pins."""
import json
import tempfile
import unittest
from pathlib import Path

from samhati import session as session_mod, skills as skills_mod
from samhati.vendor import RotatingLedger, mask_cmd, mask_record


class TestMask(unittest.TestCase):
    def test_bearer_token_is_redacted(self):
        out = mask_cmd('curl -H "Authorization: Bearer abc123def456" https://x')
        self.assertNotIn("abc123def456", out)
        self.assertIn("<redacted>", out)

    def test_password_flag_is_redacted(self):
        out = mask_cmd("mysql --password=hunter2 -u root")
        self.assertNotIn("hunter2", out)

    def test_bare_provider_keys_are_redacted(self):
        for key in ("sk-abcdefghijklmnop1234", "sk-ant-abcdefghijklmnop1234",
                    "ghp_abcdefghijklmnopqrstuvwxyz0123456789", "AIza" + "a" * 35):
            out = mask_cmd("export KEY=%s" % key)
            self.assertNotIn(key, out, key)

    def test_ordinary_command_untouched(self):
        for cmd in ("python3 -m pytest -q", "git status", "npm test"):
            self.assertEqual(mask_cmd(cmd), cmd)

    def test_mask_record_walks_nested_values(self):
        rec = mask_record({"command": "curl -H 'Authorization: Bearer tok123'",
                           "args": {"token": "sk-abcdefghijklmnop1234"},
                           "list": ["ghp_" + "a" * 30]})
        blob = json.dumps(rec)
        self.assertNotIn("tok123", blob)
        self.assertNotIn("sk-abcdefghijklmnop1234", blob)


class TestRotatingLedger(unittest.TestCase):
    def test_appends_and_reads_back(self):
        with tempfile.TemporaryDirectory() as d:
            led = RotatingLedger(Path(d) / "runs.jsonl")
            led.append({"a": 1})
            led.append({"a": 2})
            self.assertEqual([r["a"] for r in led.read_all()], [1, 2])

    def test_rotates_at_the_cap_and_keeps_history(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "runs.jsonl"
            led = RotatingLedger(path, cap=3, keep=5, days=30)
            for i in range(7):
                led.append({"i": i})
            gens = list(Path(d).glob("runs-*.jsonl"))
            self.assertTrue(gens, "no rotation happened")
            self.assertEqual(len(led.read_all()), 7, "rotation lost records")

    def test_bad_record_does_not_raise(self):
        with tempfile.TemporaryDirectory() as d:
            led = RotatingLedger(Path(d) / "r.jsonl")
            self.assertFalse(led.append({"bad": object()}))


class TestSessionMasking(unittest.TestCase):
    def test_event_is_masked_on_the_way_in(self):
        with tempfile.TemporaryDirectory() as d:
            s = session_mod.Session(root=Path(d))
            s.event("shell", command="curl -H 'Authorization: Bearer secret123'")
            self.assertNotIn("secret123", json.dumps(s.events))

    def test_saved_log_is_masked(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            s = session_mod.Session(root=root)
            s.event("shell", command="git push https://user:sk-abcdefghijklmnop1234@github.com/x")
            s.save()
            blob = (root / "runs.jsonl").read_text()
            self.assertNotIn("sk-abcdefghijklmnop1234", blob)


class TestCatalogue(unittest.TestCase):
    def test_the_catalogue_is_present_and_indexed(self):
        cat = skills_mod.Catalogue()
        self.assertGreater(cat.count, 1000, "skills/index.json missing or empty")
        self.assertEqual(len(cat.rows), cat.count)

    def test_search_finds_pdf_skills(self):
        hits = skills_mod.Catalogue().search("pdf", k=5)
        self.assertTrue(hits)
        self.assertTrue(any("pdf" in json.dumps(h).lower() for h in hits))

    def test_search_is_empty_for_nonsense(self):
        self.assertEqual(skills_mod.Catalogue().search("zzzqqqxxx"), [])

    def test_prompt_index_is_capped(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(60):
                sd = root / ("skill%02d" % i)
                sd.mkdir()
                (sd / "SKILL.md").write_text("---\nname: s%d\ndescription: d\n---\nbody\n" % i)
            lib = skills_mod.SkillLibrary([root])
            text = lib.index(limit=10)
            self.assertIn("search_skills", text)
            self.assertEqual(len([l for l in text.splitlines() if l.startswith("- ")]), 10)


class TestSearchSkillsTool(unittest.TestCase):
    def test_tool_returns_catalogue_matches(self):
        from samhati import gates, tools as tools_mod
        from samhati.undo import UndoLog
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sess = session_mod.Session(root=root / ".samhati")
            ctx = tools_mod.ToolContext(
                root=root, gate=gates.Gate({}, prompter=None), undo=UndoLog(root / ".samhati"),
                session=sess, skills=skills_mod.SkillLibrary([]),
                catalogue=skills_mod.Catalogue())
            out = tools_mod.Registry().execute("search_skills", {"query": "code review"}, ctx)
            self.assertIn("skills match", out)


if __name__ == "__main__":
    unittest.main()
