# The ACP editor bridge — specification

**Status:** proposed, not built. **Decides:** P1-02. **Depends on:** `docs/EXEC-TIER.md`
(the `exec` tier this bridge routes into).

---

## 1. What this is for

Samhati is already reachable four ways: as a CLI, as an **MCP server** (Cline, Cursor,
Claude Code, Continue, Zed), as an OpenAI-compatible endpoint, and as instructions in
`AGENTS.md`. What none of those give an editor is the thing an editor actually wants: a
**session** — a place where the agent sees the buffer you are looking at, proposes a diff
against it, and the accept/reject happens in the editor's own undo history.

MCP can call tools. It cannot say "here is the file, here is the selection, here is a
patch against it, apply it if the human says yes". That is what **ACP** (Agent Client
Protocol, the editor↔agent protocol Zed introduced) is for, and it is why this is a
separate bridge rather than another MCP tool.

| Path | Who drives | What it is good at |
|---|---|---|
| CLI | a person | one-shot commands, scripts, CI |
| MCP | the editor's agent | tools and prompts, no session state |
| **ACP** | **the editor** | **a session: buffers, selections, diffs, approvals in the editor's own UI** |

## 2. The session contract

One bridge process per editor window, speaking JSON-RPC over stdio. Four obligations:

| # | Obligation | Meaning |
|---|---|---|
| A1 | **the buffer is the truth** | a proposal is computed against the document the editor sends, never against a file re-read from disk — the unsaved buffer and the file differ, and the difference is the user's work |
| A2 | **every change is a patch** | the agent returns a diff, the editor applies it; the bridge never writes a file behind the editor's back |
| A3 | **the gate still applies** | a patch that touches a `write` path is snapshotted before it is offered; a patch that would run a command is routed through the `exec` tier and its policy, not around it |
| A4 | **the transcript is local** | prompts, buffers and patches never leave the machine except to the model endpoint the user configured; nothing is written to a remote service by the bridge |

A2 is the one that matters most and is the one an MCP server cannot honour: MCP tools write
files, and a file written behind a dirty buffer is how a user loses an afternoon.

## 3. Methods the bridge must implement

The protocol is a moving target, so this lists the *behaviour* rather than the wire
strings; `samhati/acp.py` will pin the exact names against the ACP revision in use.

| Method (behaviour) | The bridge does |
|---|---|
| `initialize` | reports the agent's name, version, and the capabilities it will honour (patches yes, terminal no until the `exec` tier has a backend) |
| `session/new` | creates a session bound to one workspace root and one policy; returns the session id |
| `session/prompt` | runs the loop for one turn and streams back **content blocks**: text, tool calls, and a **patch** |
| `session/update` | accepts editor-side changes (a file opened, a selection made) into the session's context |
| `session/cancel` | stops the loop at the next safe point, keeping the transcript |
| `session/close` | flushes the transcript and the undo log |

Streaming is required: a turn that produces nothing until it finishes is a turn the user
believes is hung.

## 4. What the bridge refuses

The bridge is a new attack surface, so the refusals are part of the specification:

- **no patch without a buffer.** A proposal that names a file the editor has not sent is
  refused — that is a write, and writes go through the `write` tier, not a patch.
- **no terminal until `exec` is contained.** If `result.sandbox == "none"` (see
  `EXEC-TIER.md` §2), the bridge advertises no terminal capability. Offering a terminal it
  cannot contain is worse than offering none.
- **no secrets in the transcript.** A buffer matching a credential pattern
  (`credential-guard`'s rules) is redacted before it enters the context, and the redaction
  is recorded.
- **no silent multi-file patch.** A patch spanning more than one file is presented as
  separate patches, because an editor applies them one undo step each and a user needs to
  be able to keep one and drop the other.

## 5. Shape of the implementation

```
samhati/acp.py          the JSON-RPC loop, the session table, the streaming writer
samhati/cli.py          `samhati acp` — one new subcommand, no new flags beyond --workspace
tests/test_acp.py       the protocol against a scripted editor (no real editor needed)
```

The test harness is the interesting part: a fake editor is a pipe and a list of expected
messages, so the bridge is testable without Zed, without a GUI, and in CI. The cases that
matter:

| Test | Asserts |
|---|---|
| a prompt streams blocks in order | text, then a tool call, then the patch — not one blob at the end |
| a patch is computed against the buffer, not the disk | the file on disk differs from the buffer; the patch matches the buffer |
| a cancelled turn stops at a safe point | no half-written patch is emitted after `session/cancel` |
| a redacted buffer never reaches the model | the fake endpoint sees the placeholder, not the secret |
| a multi-file change is split | two patches, each applying cleanly on its own |
| the terminal is absent without a sandbox | `initialize` reports no terminal capability when `result.sandbox == "none"` |

## 6. Why not just extend the MCP server

Because the two protocols answer different questions and a tool that pretends to be both
gets one of them wrong. MCP's unit is a **tool call**; ACP's unit is a **turn in a
session with a document**. Every MCP server that has tried to carry a session has ended up
with its own side-channel for "the file I am looking at", which is exactly the state ACP
standardises.

The MCP server stays. It is how Cursor and Cline use Samhati, and nothing here changes it.

## 7. Decision

1. **Ship the bridge before the `exec` tier has a backend?** *Recommendation: yes, with the
   terminal capability absent.* The patch path is the valuable half and it does not need a
   sandbox — a patch is data, and the editor applies it.
2. **Which ACP revision?** *Recommendation: pin to the one Zed ships and record the pin in
   `pyproject.toml`, so a protocol change is a visible dependency bump and not a silent
   break.*
3. **Does the bridge own the undo log, or does the editor?** *Recommendation: the editor.*
   `samhati undo` covers writes Samhati made; a patch the editor applied is the editor's to
   undo, and two undo stacks fighting is a bug with no good answer.

Nothing here is built. It is written down first for the same reason as `EXEC-TIER.md`: an
integration that arrives without a stated contract is a flag nobody can test.
