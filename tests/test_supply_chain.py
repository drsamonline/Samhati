"""Supply chain: what is in git history, and what the project is made of."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from samhati import history, sbom

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def repo_with(root: Path, commits):
    """Make a repo whose history contains exactly these file states, in order."""
    import os
    env = {**os.environ, **GIT_ENV}
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=env)
    for name, content in commits:
        (root / name).write_text(content)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True, env=env)
        subprocess.run(["git", "commit", "-qm", "c %s" % name], cwd=root, check=True, env=env)
    return root


FAKE_AWS = "AKIA" + "IOSFODNN7EXAMPLE"


class TestHistory(unittest.TestCase):
    def test_a_secret_that_was_deleted_is_still_found(self):
        """The whole point: the file is gone, the key is not."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo_with(root, [("config.py", 'aws = "%s"\n' % FAKE_AWS),
                             ("config.py", "aws = os.environ['AWS_KEY']\n")])
            self.assertNotIn(FAKE_AWS, (root / "config.py").read_text())
            hits = history.scan(root)
        self.assertTrue(hits, "a deleted secret was not found in history")
        self.assertEqual(hits[0].file, "config.py")
        self.assertEqual(hits[0].rule, "secret-aws-key")

    def test_the_same_secret_in_many_commits_is_one_finding(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            body = 'key = "%s"\n' % FAKE_AWS
            repo_with(root, [("a.py", body), ("b.py", body), ("c.py", body)])
            hits = history.scan(root)
        self.assertEqual(len(hits), 1, [h.one_line() for h in hits])

    def test_the_secret_is_never_printed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo_with(root, [("a.py", 'k = "%s"\n' % FAKE_AWS)])
            hits = history.scan(root)
        self.assertTrue(hits)
        self.assertNotIn(FAKE_AWS, json.dumps([h.as_dict() for h in hits]))
        self.assertNotIn(FAKE_AWS, history.report(hits))

    def test_a_clean_history_reports_cleanly_and_does_not_overclaim(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo_with(root, [("a.py", "x = 1\n"), ("a.py", "x = 2\n")])
            hits = history.scan(root)
        self.assertEqual(hits, [])
        text = history.report(hits)
        self.assertIn("no secrets", text)
        self.assertIn("not that the history is clean", text)

    def test_a_non_repo_is_empty_not_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(history.scan(Path(d)), [])

    def test_report_says_rotate_first(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo_with(root, [("a.py", 'k = "%s"\n' % FAKE_AWS)])
            text = history.report(history.scan(root))
        self.assertIn("Rotate", text)
        self.assertIn("damage control", text)


class TestSbom(unittest.TestCase):
    def test_four_ecosystems_at_once(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "requirements.txt").write_text("requests==2.31.0\nflask>=3\n")
            (root / "package.json").write_text(json.dumps(
                {"dependencies": {"react": "^18.2.0"}}))
            (root / "Cargo.toml").write_text(
                '[package]\nname="x"\n[dependencies]\nserde = "1.0"\n')
            (root / "go.mod").write_text(
                "module x\n\ngo 1.22\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.9.1\n)\n")
            comps = sbom.components(root)
        by_name = {c.name: c for c in comps}
        self.assertEqual(by_name["requests"].version, "==2.31.0")
        self.assertEqual(by_name["react"].version, "^18.2.0")
        self.assertEqual(by_name["serde"].version, "1.0")
        self.assertEqual(by_name["github.com/gin-gonic/gin"].version, "v1.9.1")
        self.assertEqual(by_name["requests"].purl, "pkg:pypi/requests@2.31.0")

    def test_a_manifest_with_no_dependencies_is_not_a_missing_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "pyproject.toml").write_text('[project]\nname="x"\ndependencies=[]\n')
            text = sbom.render(root)
        self.assertIn("declares no dependencies", text)
        self.assertNotIn("no dependency manifests found", text)

    def test_cyclonedx_shape(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "requirements.txt").write_text("requests==2.31.0\n")
            bom = sbom.cyclonedx(root, name="demo", version="1.0.0")
        self.assertEqual(bom["bomFormat"], "CycloneDX")
        self.assertEqual(bom["specVersion"], "1.5")
        self.assertEqual(bom["components"][0]["purl"], "pkg:pypi/requests@2.31.0")
        self.assertEqual(bom["metadata"]["component"]["name"], "demo")

    def test_unpinned_is_reported_as_unpinned_not_guessed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "requirements.txt").write_text("flask\n")
            comps = sbom.components(root)
        self.assertEqual(comps[0].version, "unpinned")
        self.assertIn("pkg:pypi/flask@unknown", comps[0].purl)

    def test_comments_and_flags_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "requirements.txt").write_text("# a comment\n-e .\n\nrequests==2.31.0\n")
            comps = sbom.components(root)
        self.assertEqual([c.name for c in comps], ["requests"])

    def test_render_is_honest_about_its_limit(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "requirements.txt").write_text("flask\n")
            text = sbom.render(root)
        self.assertIn("no version pin", text)
        self.assertIn("transitive", text)


if __name__ == "__main__":
    unittest.main()
