# Samhati

**A coding agent whose model is optional, swappable, and never trusted with execution.**

Zero dependencies. One Python package. Runs on a bare Python 3.9+, with no key, no
account, no telemetry and no network unless you ask for one.

```bash
git clone https://github.com/drsamonline/Samhati && cd Samhati
./bin/samhati doctor          # what can actually answer, right now
./bin/samhati run "add a --dry-run flag to the CLI and prove it works"
```

Samhati is a *merge*, not a fork: the safety model of pico, the routing discipline of
sui, the deterministic tier of KILN, the risk classifier design of jcode, the edit
discipline of aider, the tool/skill split of OpenClaw, and the verification rule from
forge — assembled into one loop you can read in an afternoon.

---

## Why another one

Every coding agent today makes the same three bets, and all three are wrong for a
machine that is not yours:

| The usual bet | Why it fails | What Samhati does instead |
|---|---|---|
| A model is always available | Then it is unavailable on a train, in a hospital, behind a firewall | Tier 0 does the boring 90% with no model at all |
| The model's tool call is safe | `jcode` issue #604: a user lost their home directory to `rm -rf ~` | A deterministic, no-network risk gate runs before every command |
| "Done" means the model said done | It does not | `verify` runs your tests; without PASS the status is `unverified` |

The name is the design: **संहति** — the coming-together.

---

## Three tiers, one loop

```
  task
   │
   ├─ TIER 0  deterministic ──── file ops · git · grep · glob · repo map · verify
   │          no model, no key, byte-reproducible
   │
   ├─ TIER 1  local ─────────── Ollama · llama.cpp · any OpenAI-compatible localhost
   │          no key, no network, no bill
   │
   └─ TIER 2  BYOK ──────────── sui gateway · any hosted provider
              judgement: design, debug, refactor
```

The loop itself is bounded at every step:

```
observe → retrieve → propose → gate → apply (undoable) → verify → log
                                                          │
                                        fail ─────────────┘ one repair turn, then stop
```

`max_steps` caps the run. A failed verification earns exactly one repair turn, never a
retry loop. Every mutation is snapshotted before it happens.

---

## Works out of the box

Samhati needs **no configuration file** to start. On launch it looks for a route in this
order and uses the first that answers a real request:

1. `SUI_API_KEY` / a sui gateway on `127.0.0.1:8787`
2. `OPENAI_BASE_URL` + `OPENAI_API_KEY` — which is how sui, a proxy, or a company gateway announces itself
3. Any of these, if set: `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`,
   `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `TOGETHER_API_KEY`, `MISTRAL_API_KEY`,
   `XAI_API_KEY`, `CEREBRAS_API_KEY`
4. Ollama on `127.0.0.1:11434`, then llama.cpp on `127.0.0.1:8080`

A route is **live because it answered a probe**, never because a URL was written in a
file. `samhati doctor` shows you the evidence:

```
$ samhati doctor
  LIVE sui          http://127.0.0.1:8787/v1                 ok
  off  openai       https://api.openai.com/v1                HTTP 401 …
Would use: sui / sui
Verifier: python3 -m pytest -q
```

Three wire formats cover every provider: OpenAI-compatible, Anthropic, Gemini. Adding a
vendor is a config entry, not a class:

```json
{"providers": {"my-gateway": {"kind": "openai", "base_url": "https://llm.internal/v1",
                              "key_env": "MY_GATEWAY_KEY", "model": "qwen3-coder"}}}
```

---

## Four ways to use it

**1. As a CLI** — its own loop, its own gates.

```bash
samhati run "fix the failing test in tests/test_auth.py" --yes
samhati chat
```

**2. As an MCP server** — so Cline, Cursor, Claude Code, Continue, Zed or anything else
that speaks MCP gets Samhati's gates and verifier as tools.

```json
{"mcpServers": {"samhati": {"command": "samhati", "args": ["mcp"]}}}
```

Exposes every built-in tool plus `samhati_ask`, `samhati_verify`, `samhati_risk`,
`samhati_fleet`, `samhati_undo`. Every installed skill is published as both an MCP
**prompt** and a **resource**.

**3. As an OpenAI-compatible endpoint** — Samhati as a provider for other tools.

```bash
samhati serve --port 8788
export OPENAI_BASE_URL=http://127.0.0.1:8788/v1 OPENAI_API_KEY=samhati
```

**4. As instructions** — `samhati init` writes an `AGENTS.md` into the project, which
every major coding agent already reads. Same rules, no runtime.

---

## The safety model

Four tiers, and the model never decides which one it is in.

| Tier | Examples | Default |
|---|---|---|
| `read` | read, list, glob, grep, search, repo map | allow |
| `write` | write, edit, git add/commit | allow, snapshotted first |
| `exec` | run a command, run tests, fetch a URL | ask |
| `destructive` | delete, force-push, migrations | deny |

Before any `exec`, a deterministic classifier scores the command by **blast radius**, not
by name — because a denylist keyed on `rm` misses `find -delete`, `shred`, `truncate`,
`dd` and `> file`. It returns one of four levels:

```
safe         run immediately
low          run, but record it
confirm      ask a human first        ← also where `--yes` stops
catastrophic never runs, at any setting
```

`catastrophic` is an absolute, path-based deny — `~`, `/`, `~/.ssh`, `~/.aws`,
`/dev/sd*` — and it does not depend on the parser understanding the command correctly.

```bash
$ samhati risk "rm -rf ~"
{"level": "catastrophic", "reason": "delete of a root, home or wildcard target", ...}
```

Two honest limits, stated because pretending otherwise is worse:

- This is defence in depth, **not a sandbox**. `sh -c "$(printf ...)"` defeats any static
  parser. That is why `confirm` is a question and `catastrophic` is a short absolute list.
- `--yes` auto-approves write and `safe`/`low` exec. It can never approve `destructive`.

Every write is reversible:

```bash
samhati undo          # restores the previous bytes, or removes the file it created
```

---

## What it took from where

Some of it is code, taken directly from repositories under the same licence; the rest is
design. `samhati/vendor/pico.py` names the file each function came from and what changed.
The full record is in [NOTICE](NOTICE).

| Source | Idea taken |
|---|---|
| [**jcode**](https://github.com/1jehuang/jcode) | The `command-risk` design: blast-radius classification, four levels, a catastrophic tier that bypasses parsing, and the honesty about its own limits |
| [**pico**](https://github.com/drsamonline/pico) | **Code**: `mask_cmd` (secret masking, extended), `utf8_console`, and the rotating bounded ledger. **Design**: the model may only *propose*; four risk tiers; undo as registered inverses |
| [**sui**](https://github.com/drsamonline/sui) | A route is routable because it answered. A 401 never rests a route; a 5xx does. Paid routes are never silently chosen |
| [**KILN**](https://github.com/drsamonline/KILN) | The deterministic tier: the boring 90% belongs in a compiler, not a model |
| [**forge**](https://github.com/drsamonline/forge) | Bounded attempts, loop-safety guards, and the rule that `status=done` requires proof |
| [**aider**](https://github.com/Aider-AI/aider) | Edit formats and the repo-map idea — an outline the model reads instead of the tree |
| [**opencode**](https://github.com/anomalyco/opencode) | Tool/agent/skill separation; code mode as a direction |
| [**OpenClaw**](https://github.com/openclaw/openclaw) | The tools / skills / plugins split, and "trusted gateway, untrusted execution, policy enforced by code" |
| [**Continue**](https://github.com/continuedev/continue), [**Qwen Code**](https://github.com/qwenLM/qwen-code) | Rules files and the AGENTS.md convention |
| [**search-kit**](https://github.com/drsamonline/search-kit) | The zero-dependency inverted index with tf-idf ranking and fuzzy matching |
| [**lm-kit**](https://github.com/drsamonline/lm-kit) | The three-tier model ladder: no model, small local model, your key |
| [**ai-bridge**](https://github.com/drsamonline/ai-bridge) | The no-key editor path |

Full list in [NOTICE](NOTICE).

---

## Commands

```
samhati                    set up if needed, then chat
samhati run "task"         one bounded run     [--yes] [--steps N] [--json] [--no-verify]
samhati chat               interactive session
samhati doctor             probe every route, print what answered
samhati setup              write a config, pick a route
samhati mcp                MCP server on stdio
samhati serve              OpenAI-compatible endpoint  [--port 8788]
samhati init               drop AGENTS.md + config + skills dir here
samhati fleet              git state and estate registry
samhati skills [show X]    list or print an installed skill
samhati skills search Q    search all 1,610 catalogued skills
samhati skills sync        clone the catalogue, make all of it loadable
samhati risk "cmd"         classify before you run it
samhati verify             run this project's tests
samhati undo [n]           reverse the last n mutations
samhati runs               summarise the evidence log
```

## Skills

Samhati reads the Agent Skills standard — a directory with `SKILL.md` and YAML
frontmatter. Progressive disclosure is real: the *index* (name + description) goes in the
system prompt, and the body is only read when the model calls `load_skill`.

**1,610 skills are indexed out of the box**, from the `drsamonline/skills` catalogue. They
are searched, not dumped: `search_skills("pdf")` returns the dozen that fit, and
`load_skill` reads the winner. A thousand skills cost a thousand lines of index, not a
thousand documents of context.

```bash
samhati skills search pdf        # what exists, without installing it
samhati skills sync              # clone the catalogue, make all of it loadable
samhati skills show samhati      # the skill this repo ships
```

`skills sync` clones once and points `skills_dirs` at the checkout — one copy on disk, not
a 96 MB duplicate in this repository.

Discovery order: `$SAMHATI_SKILLS`, `./.samhati/skills`, `./skills`, `~/.samhati/skills`,
plus `skills_dirs` in config. Point it at your `drsamonline/skills` checkout and all of
them are available at once.

## The evidence log

Every run appends to `.samhati/runs.jsonl`: what was proposed, what ran, what it cost,
what was verified. The file rotates at 5,000 lines and keeps the last five generations,
so a long-lived checkout cannot accumulate an unbounded log — that ledger is pico's, taken
directly.

**Credentials never reach it.** Every event is masked before it is stored: bearer tokens,
`--password`-style flags and bare provider keys (`sk-…`, `ghp_…`, `AIza…`) are replaced
with `<redacted>`. That masker is pico's `mask_cmd`, extended for the shapes a coding
agent actually leaks.

```bash
samhati runs
{"runs": 12, "done": 9, "unverified": 2, "blocked": 1, "writes": 41, "denied": 3}
```

`status=unverified` is a first-class outcome. A run whose tests failed says so, and says
it in the same file as the ones that passed.

---

## Install

```bash
# from a checkout, no install
./bin/samhati --help

# or make it a command
pip install --user .
samhati doctor
```

Python 3.9–3.13. No runtime dependencies, no build step, no native modules.

## Tests

```bash
python3 -m unittest discover -s tests
```

52 tests, no network, no key, no mocks of the filesystem — the risk classifier, the gates,
the undo log, the loop, the MCP transport and the HTTP endpoint are all exercised for real.

## Limits, stated plainly

- No LSP integration yet; the repo map is regex-based, not tree-sitter.
- Code mode (model writes a program that calls tools) is not implemented — Samhati uses
  batched JSON tool calls.
- Streaming is not implemented; responses arrive whole.
- The classifier is heuristic. It raises recall at the cost of false positives, on purpose.

## Licence

**PolyForm Noncommercial 1.0.0.** Free to use, change and share for any noncommercial
purpose; commercial use needs a separate licence. See [LICENSE](LICENSE) and
[NOTICE](NOTICE).

The licence matches the rest of the estate — pico, KILN, lm-kit, search-kit, weft8-kit,
registry and ai-bridge all carry it — which is what makes taking code directly between
these repositories possible rather than merely tempting. `sui` is MIT and permissive
upward.
