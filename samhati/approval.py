"""Approval gates — a decision a person makes, recorded so it can be checked later.

The design is `docs/APPROVAL-GATES.md` (P3-02). This is the code.

An action that is allowed and consequential — a merge, a push, a file deleted, a licence issued,
a message sent in the user's name — is not the exec tier's problem: containment is
`docs/EXEC-TIER.md`, permission is here. A confirmation prompt answers "did you mean this?" and
then forgets; a gate has to answer, afterwards, **who approved it, what exactly did they approve,
and what happened next**. So the gate is a record, not a prompt.

Four properties, each of which a test below breaks on purpose:

* **the digest binds the approval to the payload** — approving "a push" is not approving the push
  that happens ten seconds later with a different diff;
* **expiry is short** — an approval granted this morning is not consent for this afternoon;
* **a reason is required** — a gate that accepts "ok" teaches people to type "ok";
* **three decisions, not two** — `approved`, `denied`, `expired`. A timeout is not a denial and
  must not be recorded as one.

And four refusals: no blank cheque (an approval is scoped to one digest and one expiry), no
approval by an agent (the approver must be a person), no replay (an id is consumed on use), and
no silence as consent (expiry denies).

    gate = ApprovalGate("approvals.jsonl")
    req = gate.request("git.push", "drsamonline/HMS#main", payload=diff_bytes, actor="sohilmomin")
    gate.decide(req["id"], "approved", reason="batch-128 tests pass", actor="sohilmomin")
    ok, why = gate.authorise(req["id"], payload=diff_bytes)      # ok is True, once
    ok, why = gate.authorise(req["id"], payload=diff_bytes)      # refused: already used

Project : Samhati
Author  : Dr. Sohil Momin
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

__all__ = ["ApprovalGate", "Decision", "digest_of", "DEFAULT_TTL_SECONDS"]

DEFAULT_TTL_SECONDS = 600

#: An agent may not approve its own action. The prefix is how the caller names itself; a record
#: whose approver looks like an agent is refused rather than trusted.
AGENT_PREFIXES = ("agent:", "model:", "samhati:")


def digest_of(payload: Any) -> str:
    """The digest an approval is bound to.

    Accepts bytes, str or any JSON-serialisable object, and canonicalises so the same payload
    always hashes the same way — a dict whose keys were inserted in a different order is the same
    payload and must not look like a different one.
    """
    if isinstance(payload, bytes):
        body = payload
    elif isinstance(payload, str):
        body = payload.encode("utf-8")
    else:
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return "sha256:" + hashlib.sha256(body).hexdigest()


@dataclass
class Decision:
    """One approval request and everything that has happened to it."""

    id: str
    action: str
    target: str
    digest: str
    requested_by: str
    requested_at: float
    expires_at: float
    state: str = "pending"                      # pending | approved | denied | expired | used
    reason: str = ""
    decided_by: str = ""
    decided_at: float | None = None
    history: list = field(default_factory=list)
    #: No `expired` property: expiry is a question for the gate's clock, and a property that
    #: reads `time.time()` is a property that cannot be tested with a fake clock. The first
    #: version had one, and every approval in the suite was "expired before it was decided".


class ApprovalGate:
    """An append-only approval log, and the rules that read it.

    Every method appends to the file; nothing rewrites it. `load()` rebuilds the state, so the
    file is the truth and a restart loses nothing.
    """

    def __init__(self, path: str | Path, *, ttl_seconds: int = DEFAULT_TTL_SECONDS,
                 clock: Callable[[], float] | None = None) -> None:
        self.path = Path(path)
        self.ttl = int(ttl_seconds)
        self._clock = clock or time.time
        self._records: list[dict] = []
        if self.path.exists():
            self._read()

    # ---------------------------------------------------------------- storage

    def _read(self) -> None:
        self._records = []
        for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                self._records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{self.path} line {number} is not JSON: {exc}") from exc

    def _append(self, record: dict) -> dict:
        record.setdefault("at", self._clock())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
        self._records.append(record)
        return record

    # ------------------------------------------------------------------ read

    def _find(self, approval_id: str) -> Decision | None:
        """Replay the log into one decision. Unknown ids are None, not an exception."""
        base: dict | None = None
        state, reason, decided_by, decided_at, history = "pending", "", "", None, []
        for record in self._records:
            if record.get("id") != approval_id:
                continue
            history.append(record)
            kind = record.get("kind")
            if kind == "request":
                base = record
            elif kind == "decision":
                state = record.get("decision", "denied")
                reason = record.get("reason", "")
                decided_by = record.get("actor", "")
                decided_at = record.get("at")
            elif kind == "consumed":
                state = "used"
            elif kind == "expired":
                state = "expired"
        if base is None:
            return None
        return Decision(
            id=approval_id,
            action=base.get("action", ""),
            target=base.get("target", ""),
            digest=base.get("digest", ""),
            requested_by=base.get("actor", ""),
            requested_at=float(base.get("at", 0)),
            expires_at=float(base.get("expires", 0)),
            state=state, reason=reason, decided_by=decided_by, decided_at=decided_at,
            history=history,
        )

    def get(self, approval_id: str) -> Decision | None:
        return self._find(approval_id)

    def pending(self) -> list[Decision]:
        out = []
        for record in self._records:
            if record.get("kind") == "request":
                found = self._find(record["id"])
                if found and found.state == "pending":
                    out.append(found)
        return out

    # --------------------------------------------------------------- the gate

    def request(self, action: str, target: str, *, payload: Any, actor: str) -> dict:
        """Ask for approval of one action on one payload. Returns the request record."""
        if not action or not str(action).strip():
            raise ValueError("an approval needs an action")
        if not actor or not str(actor).strip():
            raise ValueError("an approval request needs a requester")
        approval_id = "ap-" + time.strftime("%Y%m%d", time.gmtime(self._clock())) + "-" + uuid.uuid4().hex[:8]
        return self._append({
            "kind": "request",
            "id": approval_id,
            "action": str(action),
            "target": str(target),
            "digest": digest_of(payload),
            "actor": str(actor),
            "expires": self._clock() + self.ttl,
        })

    def decide(self, approval_id: str, decision: str, *, reason: str, actor: str) -> dict:
        """Record a person's decision. `decision` is `approved` or `denied`."""
        if decision not in ("approved", "denied"):
            raise ValueError("a decision is 'approved' or 'denied' — expiry is recorded by the gate, not by a person")
        if not reason or not str(reason).strip():
            raise ValueError("a decision needs a reason; a gate that accepts 'ok' teaches people to type 'ok'")
        if not actor or not str(actor).strip():
            raise ValueError("a decision needs an approver")
        if str(actor).lower().startswith(AGENT_PREFIXES):
            raise ValueError("an agent cannot approve its own action — the approver must be a person")
        found = self._find(approval_id)
        if found is None:
            raise KeyError(f"no approval {approval_id}")
        if found.state != "pending":
            raise ValueError(f"approval {approval_id} is already {found.state}")
        if self._clock() > found.expires_at:
            self._expire(found)
            raise ValueError(f"approval {approval_id} expired before it was decided")
        return self._append({
            "kind": "decision", "id": approval_id, "decision": decision,
            "reason": str(reason), "actor": str(actor),
        })

    def authorise(self, approval_id: str, *, payload: Any) -> tuple[bool, str]:
        """May this exact payload proceed? Consumes the approval when it says yes.

        The digest is checked before anything else, because an approval for a different payload
        is the failure this whole file exists to prevent.
        """
        found = self._find(approval_id)
        if found is None:
            return False, f"no approval {approval_id}"
        if found.digest != digest_of(payload):
            return False, ("the payload does not match the approved digest — "
                           "an approval for one change is not an approval for another")
        if found.state == "used":
            return False, "this approval has already been used once"
        if found.state == "expired":
            return False, "this approval expired"
        if found.state == "denied":
            return False, f"denied: {found.reason or 'no reason recorded'}"
        if found.state == "pending":
            return False, "nobody has decided this yet — silence is not consent"
        if self._clock() > found.expires_at:
            self._expire(found)
            return False, "this approval expired"
        self._append({"kind": "consumed", "id": approval_id})
        return True, f"approved by {found.decided_by}: {found.reason}"

    def _expire(self, found: Decision) -> None:
        self._append({"kind": "expired", "id": found.id})
