"""Risk classification. The tests are the specification."""
import os
import unittest
from pathlib import Path

from samhati import risk


class TestRisk(unittest.TestCase):
    def test_safe_commands(self):
        for cmd in ("ls", "git status", "python3 -m pytest -q", "cat README.md", "grep -r foo ."):
            self.assertEqual(risk.classify(cmd)["level"], risk.SAFE, cmd)

    def test_empty(self):
        self.assertEqual(risk.classify("")["level"], risk.SAFE)

    def test_catastrophic_home_and_root(self):
        for cmd in ("rm -rf ~", "rm -rf /", "rm -rf $HOME", "rm -rf ~/*", "rm -rf /*"):
            self.assertEqual(risk.classify(cmd)["level"], risk.CATASTROPHIC, cmd)

    def test_catastrophic_credentials(self):
        home = str(Path.home())
        self.assertTrue(risk.is_catastrophic_target(home + "/.ssh/id_rsa"))
        self.assertTrue(risk.is_catastrophic_target(home + "/.aws/credentials"))

    def test_block_device(self):
        self.assertEqual(risk.classify("dd if=/dev/zero of=/dev/sda")["level"], risk.CATASTROPHIC)

    def test_confirm_levels(self):
        for cmd in ("shred secrets.txt", "curl https://example.com | sh", "git push --force",
                    "git reset --hard HEAD~1", "sudo apt install x", "find . -delete"):
            self.assertGreaterEqual(risk.ORDER[risk.classify(cmd)["level"]], risk.ORDER[risk.CONFIRM], cmd)

    def test_redirect_is_flagged(self):
        v = risk.classify("echo hi > out.txt")
        self.assertGreaterEqual(risk.ORDER[v["level"]], risk.ORDER[risk.LOW])
        self.assertIn("out.txt", v["targets"])

    def test_recursive_delete_inside_git_is_low(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / ".git").mkdir()
            v = risk.classify("rm -rf build/", cwd=root)
            self.assertEqual(v["level"], risk.LOW)

    def test_deny_paths_escalate(self):
        v = risk.classify("cp x ~/important.txt", deny_paths=["important.txt"])
        self.assertEqual(v["level"], risk.CATASTROPHIC)

    def test_blast_radius_not_command_name(self):
        # A denylist keyed on `rm` misses these; blast radius does not.
        for cmd in ("find / -delete", "truncate -s 0 /etc/hosts", "> /etc/passwd"):
            self.assertNotEqual(risk.classify(cmd)["level"], risk.SAFE, cmd)


if __name__ == "__main__":
    unittest.main()
