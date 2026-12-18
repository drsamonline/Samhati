# Approval gates — a decision a person makes, recorded so it can be checked later

**Recorded 2026-12-17 by the integration plan (P3-02). Owner: DR SOHIL MOMIN.**
**Status: design recorded, not built. Read for this: kwant's approval-gate UX (Part 7).**

## Why a gate, and not a confirmation prompt

Samhati's tiers already decide what may run: `docs/EXEC-TIER.md` (P1-01) contains the command
and names its guarantees, and the classifier refuses the obvious. What is missing is the middle
case — an action that is *allowed* and *consequential*: a merge, a push, a file deleted, a
licence issued, a message sent in the user's name.

A confirmation dialog answers "did you mean this?" and then forgets. A gate has to answer three
questions **after** the fact: who approved it, what exactly did they approve, and what did the
system do next. So the gate is a record, not a prompt.

## The decision record

One JSON object per decision, appended to `approvals.jsonl`:

```json
{"id":"ap-2026-12-17-0007","at":"2026-12-17T09:14:03Z","actor":"sohilmomin",
 "action":"git.push","target":"drsamonline/HMS#main","digest":"sha256:9f2c…",
 "decision":"approved","reason":"the batch-128 tests pass","expires":"2026-12-17T09:24:03Z"}
```

Four properties make it worth writing down:

- **`digest` binds the approval to the exact payload.** Approving "a push" is not approving the
  push that happens ten seconds later with a different diff. The gate hashes what it will do and
  the approval names that hash; a mismatch is a refusal, not a re-prompt.
- **`expires` makes consent short-lived.** A default of ten minutes, configurable, because an
  approval granted this morning is not consent for this afternoon.
- **`reason` is required.** A gate that accepts "ok" as a reason is a gate that teaches people to
  type "ok".
- **`decision` has three values, not two**: `approved`, `denied`, `expired`. A denial is
  information; a timeout is not a denial and must not be recorded as one.

## What the gate refuses

1. **A blank cheque.** There is no "always allow this action" that is not scoped to a digest and
   an expiry. A standing approval is a policy, and policy is the exec tier's job.
2. **Approval by the agent.** The approving actor must be a person, and the record carries the
   actor — an agent that can approve its own action has no gate at all.
3. **Replay.** A record already used to authorise one action cannot authorise a second: the id
   is consumed on use, and a reused id is refused loudly.
4. **Silence as consent.** Expiry denies. Nothing proceeds because nobody answered.

## How it fits what exists

- **P3-02's orchestration in Forge** writes to this file: the engineer's branch, the human merge,
  the reason. That is the `approvals.jsonl` in `forge/docs/AGENT-ORCHESTRATION.md`.
- **The exec tier** stays separate: containment is `EXEC-TIER.md`, permission is here. A command
  can be contained and still need approval, and the two must not be confused.
- **The transcript stays local.** An approval record is not telemetry: it is written beside the
  work, in the repository or the run directory, and never shipped anywhere.

## Done when

- A consequential action without a matching, unexpired, unused approval is refused, with a
  sentence naming the digest.
- An approval whose digest does not match the payload is refused, and the mismatch is recorded.
- An expired approval is recorded as `expired`, and the action does not proceed.
- `approvals.jsonl` answers "who approved this push, when, and why" for a real push.
