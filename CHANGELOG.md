# Changelog

## 0.2.0 — 2026-12-04

Licence, real code, and the full skill catalogue.

### Changed

- **Licence: MIT → PolyForm Noncommercial 1.0.0**, matching the rest of the estate (pico,
  KILN, lm-kit, search-kit, weft8-kit, registry, ai-bridge), so code can move between these
  repositories instead of only inspiring them.
- `NOTICE` rewritten to separate **code taken directly** from **design borrowed**, with the
  source file named for every vendored function.

### Added

- **`samhati/vendor/pico.py`** — code taken directly from pico: `mask_cmd` (extended to
  cover HTTP headers, `--password`-style flags and bare provider keys), `utf8_console`, and
  `RotatingLedger`.
- **Secret masking on every log write.** Bearer tokens, `--token=…` flags, `sk-…`,
  `sk-ant-…`, `ghp_…`, `AIza…`, `xox…` and JWT shapes are redacted before an event reaches
  `.samhati/runs.jsonl`.
- **Rotating evidence log.** 5,000-line cap, five generations kept, anything older than 30
  days dropped — fixes the unbounded `runs.jsonl` growth in 0.1.0.
- **The full skill catalogue**: `skills/index.json` indexes 1,610 skills (id, name,
  category, description, tags).
- **`search_skills` tool** — the catalogue is searched on demand rather than dumped into
  the system prompt, and the prompt index is capped at 40 with a pointer to the search.
- **`samhati skills search Q`** and **`samhati skills sync`** — sync clones the catalogue
  once and adds it to `skills_dirs`; nothing is duplicated into the repo.

### Fixed

- `runs.jsonl` grew without limit.
- Commands containing credentials were written to the evidence log verbatim.
- The system prompt grew linearly with the number of installed skills.

## 0.1.0 — 2026-12-04

First release. The loop, the gate, the four interfaces.

### Added

- **Agent loop** with a step budget, one bounded repair turn, and a verification gate that
  makes `unverified` a first-class outcome.
- **Provider layer**: OpenAI-compatible (sui, OpenAI, Groq, OpenRouter, DeepSeek, Together,
  Mistral, xAI, Cerebras, Ollama, llama.cpp), Anthropic, Gemini, and a scripted mock.
  A 401 is never retried; a 5xx rests the route.
- **Zero-setup discovery**: finds a route by probing, in a fixed order, with no config file.
- **Deterministic risk classifier**: four levels by blast radius, with an absolute
  catastrophic deny for `~`, `/`, `~/.ssh`, `~/.aws` and block devices.
- **Four gates**: read / write / exec / destructive, with `--yes` unable to approve
  destructive and non-interactive runs unable to approve anything unset.
- **Universal undo**: every mutation snapshotted; `samhati undo` restores previous bytes or
  removes a created file.
- **Tool surface**: read/write/edit, list/glob/grep, shell, git, code search, repo map,
  skills, todos, verification, web fetch — all schema-typed, all path-confined.
- **Context**: zero-dependency inverted index with tf-idf, prefix and fuzzy matching; a
  regex symbol outline; transcript compaction that drops the oldest tool output first.
- **Skills**: Agent Skills standard with progressive disclosure.
- **MCP server** over stdio JSON-RPC: tools, resources and prompts, no SDK.
- **OpenAI-compatible server**: `/v1/chat/completions`, `/v1/models`, `/health`.
- **Evidence log**: `.samhati/runs.jsonl` plus `samhati runs` for the numbers.
- **53 tests**, no network and no key required.

### Known gaps

- No LSP; the repo map is regex-based rather than tree-sitter.
- No code mode (a program that calls tools); batched JSON tool calls instead.
- No streaming responses.
