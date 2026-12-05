"""Acknowledging a finding: once told, a fixture stops shouting — a new one still does."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from samhati import history

FAKE = "AKIA" + "IOSFODNN7EXAMPLE"
GIT = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def repo(root: Path, files):
    env = {**os.environ, **GIT}
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=env)
    for name, body in files:
        (root / name).write_text(body)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True, env=env)
        subprocess.run(["git", "commit", "-qm", name], cwd=root, check=True, env=env)
    return root


class TestAcknowledge(unittest.TestCase):
    def test_an_acknowledged_finding_stops_being_new(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo(root, [("a.py", 'k = "%s"\n' % FAKE)])
            first = history.annotate(history.scan(root), root)
            self.assertEqual(len(history.split(first)[0]), 1, "not new before ack")

            history.acknowledge(root, history.scan(root))
            after = history.annotate(history.scan(root), root)
            fresh, old = history.split(after)
        self.assertEqual(len(fresh), 0)
        self.assertEqual(len(old), 1)

    def test_a_new_finding_still_reports(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo(root, [("a.py", 'k = "%s"\n' % FAKE)])
            history.acknowledge(root, history.scan(root))
            (root / "b.py").write_text('other = "ghp_' + "abcdefghijklmnopqrstuvwxyz0123" + '"\n')
            subprocess.run(["git", "add", "-A"], cwd=root, check=True,
                           env={**os.environ, **GIT})
            subprocess.run(["git", "commit", "-qm", "b"], cwd=root, check=True,
                           env={**os.environ, **GIT})
            fresh, old = history.split(history.annotate(history.scan(root), root))
        self.assertTrue(fresh, "a new secret was swallowed by the acknowledgement")
        self.assertEqual(len(old), 1)

    def test_the_report_separates_the_two(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo(root, [("a.py", 'k = "%s"\n' % FAKE)])
            history.acknowledge(root, history.scan(root))
            hits = history.annotate(history.scan(root), root)
            text = history.report(hits)
        self.assertIn("no new secrets", text)
        self.assertIn("acknowledged as deliberate", text)

    def test_the_fingerprint_survives_a_moved_line(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo(root, [("a.py", 'k = "%s"\n' % FAKE)])
            before = history.scan(root)[0].fingerprint
            (root / "a.py").write_text('\n\nk = "%s"\n' % FAKE)
            subprocess.run(["git", "commit", "-qam", "move"], cwd=root, check=True,
                           env={**os.environ, **GIT})
            after = history.scan(root)[0].fingerprint
        self.assertEqual(before, after, "moving a line must not make a known finding new")

    def test_the_file_says_how_to_undo_it(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo(root, [("a.py", 'k = "%s"\n' % FAKE)])
            path = history.acknowledge(root, history.scan(root))
            data = json.loads(path.read_text())
        self.assertIn("Delete an entry", data["note"])
        self.assertEqual(len(data["known"]), 1)

    def test_no_acknowledgements_is_an_empty_set(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(history.load_known(Path(d)), set())


if __name__ == "__main__":
    unittest.main()
