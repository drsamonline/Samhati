# AGENTS.md

This file is read by Samhati, Cline, Cursor, Claude Code, Codex, Continue and anything
else that follows the AGENTS.md convention. It describes how to work **in this
repository**, and it is also the contract Samhati itself is held to.

## What this is

Samhati is a zero-dependency Python coding agent. It has three model tiers (none, local,
BYOK), a deterministic risk gate in front of every shell command, and a verification step
that decides whether a run is `done` or `unverified`.

## Layout

```
samhati/
  lang.py       the 25-language registry: markers, commands, symbols, imports
  diagnostics.py  nine output formats → structured errors; safe repairs
  audit.py      deterministic security rules
  perf.py       loop-aware performance smells + the benchmark harness
  impact.py     import graph, dependents, affected tests
  reverse.py    ELF/PE/Mach-O parsing, entropy, strings, evidence table
  webclone.py   page capture, DESIGN.md tokens, fidelity scoring
  delegate.py   parallel tasks, one worktree each, never merged
  codemode.py   the restricted interpreter behind code mode
  lsp.py        language server client: definitions, references, diagnostics
  plugins.py    the plugin API: discovery, consent, static inspection
  paths.py      the only place a path becomes a string (always POSIX)
  preflight.py  environment checks and install commands
  problems.py   the per-run problem registry and the crash block
  config.py     provider discovery, config merge, the zero-setup scan
  providers.py  one chat() interface; OpenAI-compatible, Anthropic, Gemini, mock
  risk.py       deterministic blast-radius classifier (the safety floor)
  gates.py      four tiers: read / write / exec / destructive
  undo.py       snapshot before mutation; replay in reverse
  tools.py      the typed tool surface and its schemas
  context.py    inverted index, repo map, transcript compaction
  skills.py     Agent Skills loader (SKILL.md + frontmatter, progressive disclosure)
  agent.py      the bounded loop and the verification gate
  session.py    the evidence log (.samhati/runs.jsonl)
  mcp.py        MCP server over stdio JSON-RPC
  server.py     OpenAI-compatible HTTP endpoint
  fleet.py      git state and estate registry awareness
  cli.py        the command line
tests/          unittest, no network, no key
skills/         the skills Samhati ships with
```

## Rules for working here

1. **Read before you edit.** `read_file` the exact lines, then `edit_file` with an exact
   match. Never rewrite a file you have not read.
2. **Stdlib only.** `import` nothing outside the standard library, ever. No `requests`,
   no `pydantic`, no `yaml`, no MCP SDK. If a dependency feels necessary, the design is
   wrong.
3. **Python 3.9 compatible.** `from __future__ import annotations` at the top of every
   module; no `match`, no `X | Y` at runtime, no `dict | dict`.
4. **Every claim gets a test.** A safety claim without a test in `tests/` is a comment.
5. **Never weaken a gate to make a test pass.** If a test fails, the code or the test is
   wrong — not the safety floor.
6. **A new rule needs a test that fails when the rule is wrong.** The security and
   performance rules are the easiest place to add a false positive; `tests/test_engines.py`
   is where it gets caught.
7. **Windows is a first-class target.** No `os.fork`, no POSIX-only paths, no symlink
   assumptions.

## Verify

```bash
python3 -m unittest discover -s tests      # must be green before any commit
python3 -m samhati doctor                  # must not crash with no keys set
python3 -m samhati risk "rm -rf ~"         # must print catastrophic
python3 -m samhati audit --min-severity high   # must be clean in samhati/
python3 -m samhati perf --min-severity high    # must be clean in samhati/
python3 -m samhati re /bin/ls | head -20        # must not crash, and must cite sources
python3 -m samhati doctor --json --no-probe     # every check must carry a status
```

A change is not done until all three pass. `status=done` requires proof — that rule is
enforced in `agent.py` and applies to humans too.

## Things that will get a change rejected

- A new runtime dependency.
- A tool that runs without passing through `gate.check()`.
- A path that is not resolved through `ToolContext.path()`.
- A `print()` of a secret, a key, or a whole environment.
- Auto-approving `destructive`, in any mode, for any reason.
- A plugin that can register a `destructive` tool, shadow a built-in, or load without
  being named in `plugins.enabled`.
- A reverse-engineering feature that unpacks, decrypts or bypasses protection.
- A `try/except` that swallows an error without recording it in `problems`.
- A skipped check reported as a pass.
- A claim about a binary with no source column, or a fidelity score presented as a
  screenshot diff.
