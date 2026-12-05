"""The skill lockfile: a set you can reproduce, and drift you can see."""
import json
import tempfile
import unittest
from pathlib import Path

from samhati import skills

SKILL = """---
name: {name}
description: {description}
version: {version}
---
{body}
"""


def make(root: Path, name: str, description="A skill.", version="1.0.0", body="Do it."):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        SKILL.format(name=name, description=description, version=version, body=body))
    return folder


class TestDigest(unittest.TestCase):
    def test_a_digest_is_stable_and_short(self):
        with tempfile.TemporaryDirectory() as d:
            make(Path(d), "a")
            skill = skills.Skill(Path(d) / "a" / "SKILL.md")
            self.assertEqual(skill.digest, skill.digest)
            self.assertEqual(len(skill.digest), 16)

    def test_a_changed_file_changes_the_digest(self):
        with tempfile.TemporaryDirectory() as d:
            make(Path(d), "a")
            first = skills.Skill(Path(d) / "a" / "SKILL.md").digest
            make(Path(d), "a", body="Something else.")
            second = skills.Skill(Path(d) / "a" / "SKILL.md").digest
        self.assertNotEqual(first, second)

    def test_version_is_read_from_the_frontmatter(self):
        with tempfile.TemporaryDirectory() as d:
            make(Path(d), "a", version="2.3.4")
            self.assertEqual(skills.Skill(Path(d) / "a" / "SKILL.md").version, "2.3.4")


class TestLockAndVerify(unittest.TestCase):
    def _library(self, root):
        return skills.SkillLibrary([root])

    def test_lock_then_verify_is_clean(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            make(root, "a")
            make(root, "b")
            lockfile = root / "lock.json"
            skills.lock(self._library(root), lockfile)
            result = skills.verify(self._library(root), lockfile)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["locked"], 2)
        self.assertIn("match the lock", skills.render_verify(result))

    def test_an_added_skill_is_drift(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            make(root, "a")
            lockfile = root / "lock.json"
            skills.lock(self._library(root), lockfile)
            make(root, "b")
            result = skills.verify(self._library(root), lockfile)
        self.assertFalse(result["ok"])
        self.assertEqual(result["added"], ["b"])

    def test_a_removed_skill_is_drift(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            make(root, "a")
            make(root, "b")
            lockfile = root / "lock.json"
            skills.lock(self._library(root), lockfile)
            import shutil
            shutil.rmtree(root / "b")
            result = skills.verify(self._library(root), lockfile)
        self.assertEqual(result["removed"], ["b"])

    def test_a_changed_skill_is_drift(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            make(root, "a")
            lockfile = root / "lock.json"
            skills.lock(self._library(root), lockfile)
            make(root, "a", body="Rewritten instructions.")
            result = skills.verify(self._library(root), lockfile)
        self.assertEqual(result["changed"], ["a"])

    def test_the_lock_records_version_and_digest(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            make(root, "a", version="0.9.0")
            lockfile = skills.lock(self._library(root), root / "lock.json")
            data = json.loads(lockfile.read_text())
        entry = data["skills"][0]
        self.assertEqual(entry["version"], "0.9.0")
        self.assertEqual(len(entry["digest"]), 16)
        self.assertEqual(data["count"], 1)

    def test_a_missing_lockfile_is_an_error_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d:
            result = skills.verify(self._library(Path(d)), Path(d) / "nope.json")
        self.assertFalse(result["ok"])
        self.assertIn("cannot read", result["error"])

    def test_render_says_how_to_accept_a_change(self):
        text = skills.render_verify({"ok": False, "locked": 1, "installed": 1,
                                     "added": [], "removed": [], "changed": ["a"]})
        self.assertIn("samhati skills lock", text)


if __name__ == "__main__":
    unittest.main()
