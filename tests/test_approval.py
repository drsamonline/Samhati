"""Approval gates — the record, the digest, the expiry, and the four refusals.

The design is docs/APPROVAL-GATES.md. Every case here breaks one of its promises on purpose,
because a gate that has only ever said yes has not been tested.
"""

import json
import tempfile
import unittest
from pathlib import Path

from samhati.approval import ApprovalGate, digest_of


class Clock:
    """A clock the test owns, so expiry is a fact rather than a sleep."""

    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class GateTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="approvals-")
        self.path = Path(self.dir) / "approvals.jsonl"
        self.clock = Clock()
        self.gate = ApprovalGate(self.path, ttl_seconds=600, clock=self.clock)
        self.payload = b"diff --git a/x b/x\n+one line\n"

    def ask(self, payload=None, actor="sohilmomin"):
        return self.gate.request("git.push", "drsamonline/HMS#main",
                                 payload=self.payload if payload is None else payload, actor=actor)

    # ------------------------------------------------------------- the happy path

    def test_an_approved_action_proceeds_once(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="batch-128 tests pass", actor="sohilmomin")
        ok, why = self.gate.authorise(req["id"], payload=self.payload)
        self.assertTrue(ok, why)
        self.assertIn("batch-128 tests pass", why)

    def test_an_approval_is_consumed_on_use(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="ok to push", actor="sohilmomin")
        self.assertTrue(self.gate.authorise(req["id"], payload=self.payload)[0])
        ok, why = self.gate.authorise(req["id"], payload=self.payload)
        self.assertFalse(ok)
        self.assertIn("already been used", why)

    # ------------------------------------------------------------------ the digest

    def test_a_different_payload_is_refused(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="this exact diff", actor="sohilmomin")
        ok, why = self.gate.authorise(req["id"], payload=b"a different diff\n")
        self.assertFalse(ok)
        self.assertIn("does not match the approved digest", why)

    def test_the_same_dict_hashes_the_same_way(self):
        self.assertEqual(digest_of({"a": 1, "b": 2}), digest_of({"b": 2, "a": 1}))

    def test_a_refused_digest_does_not_consume_the_approval(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="this diff", actor="sohilmomin")
        self.assertFalse(self.gate.authorise(req["id"], payload=b"wrong")[0])
        self.assertTrue(self.gate.authorise(req["id"], payload=self.payload)[0],
                        "the real payload must still be allowed after a mismatched attempt")

    # ----------------------------------------------------------------- the expiry

    def test_an_expired_approval_is_refused_and_recorded_as_expired(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="push it", actor="sohilmomin")
        self.clock.advance(601)
        ok, why = self.gate.authorise(req["id"], payload=self.payload)
        self.assertFalse(ok)
        self.assertIn("expired", why)
        self.assertEqual(self.gate.get(req["id"]).state, "expired")

    def test_a_decision_after_expiry_is_refused(self):
        req = self.ask()
        self.clock.advance(601)
        with self.assertRaises(ValueError) as caught:
            self.gate.decide(req["id"], "approved", reason="late", actor="sohilmomin")
        self.assertIn("expired", str(caught.exception))

    def test_silence_is_not_consent(self):
        req = self.ask()
        ok, why = self.gate.authorise(req["id"], payload=self.payload)
        self.assertFalse(ok)
        self.assertIn("silence is not consent", why)

    # --------------------------------------------------------------- the refusals

    def test_a_decision_needs_a_reason(self):
        req = self.ask()
        with self.assertRaises(ValueError) as caught:
            self.gate.decide(req["id"], "approved", reason="  ", actor="sohilmomin")
        self.assertIn("reason", str(caught.exception))

    def test_an_agent_cannot_approve(self):
        req = self.ask()
        with self.assertRaises(ValueError) as caught:
            self.gate.decide(req["id"], "approved", reason="I checked it myself", actor="agent:samhati")
        self.assertIn("must be a person", str(caught.exception))

    def test_a_denial_is_a_decision_and_says_why(self):
        req = self.ask()
        self.gate.decide(req["id"], "denied", reason="wrong branch", actor="sohilmomin")
        ok, why = self.gate.authorise(req["id"], payload=self.payload)
        self.assertFalse(ok)
        self.assertIn("wrong branch", why)
        self.assertEqual(self.gate.get(req["id"]).state, "denied")

    def test_expired_is_not_a_denial(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="push", actor="sohilmomin")
        self.clock.advance(601)
        self.gate.authorise(req["id"], payload=self.payload)
        self.assertEqual(self.gate.get(req["id"]).state, "expired")

    def test_an_unknown_approval_is_refused(self):
        ok, why = self.gate.authorise("ap-nope", payload=self.payload)
        self.assertFalse(ok)
        self.assertIn("no approval", why)

    def test_a_decision_twice_is_refused(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="yes", actor="sohilmomin")
        with self.assertRaises(ValueError):
            self.gate.decide(req["id"], "denied", reason="no", actor="sohilmomin")

    def test_an_expiry_cannot_be_recorded_by_a_person(self):
        req = self.ask()
        with self.assertRaises(ValueError) as caught:
            self.gate.decide(req["id"], "expired", reason="timed out", actor="sohilmomin")
        self.assertIn("expiry is recorded by the gate", str(caught.exception))

    # ---------------------------------------------------------------- the record

    def test_the_log_is_append_only_and_reloads(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="push it", actor="sohilmomin")
        before = self.path.read_text(encoding="utf-8")
        again = ApprovalGate(self.path, ttl_seconds=600, clock=self.clock)
        self.assertEqual(len(again.get(req["id"]).history), 2)
        self.assertTrue(self.path.read_text(encoding="utf-8").startswith(before))
        self.assertTrue(again.authorise(req["id"], payload=self.payload)[0])

    def test_the_record_answers_who_what_and_why(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="batch-128 green", actor="sohilmomin")
        found = self.gate.get(req["id"])
        self.assertEqual(found.action, "git.push")
        self.assertEqual(found.target, "drsamonline/HMS#main")
        self.assertEqual(found.decided_by, "sohilmomin")
        self.assertEqual(found.reason, "batch-128 green")
        self.assertEqual(found.digest, digest_of(self.payload))

    def test_a_pending_request_is_listed(self):
        req = self.ask()
        self.assertEqual([d.id for d in self.gate.pending()], [req["id"]])

    def test_a_malformed_line_is_reported_not_skipped(self):
        self.path.write_text('{"kind": "request"}\nnot json\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            ApprovalGate(self.path)

    def test_the_file_is_jsonl(self):
        req = self.ask()
        self.gate.decide(req["id"], "approved", reason="yes", actor="sohilmomin")
        lines = self.path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertIsInstance(json.loads(line), dict)


if __name__ == "__main__":
    unittest.main()
