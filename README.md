# Samhati

<!-- visual:start -->
<p align="center">
  <img src="assets/readme/card.svg" alt="Samhati: A coding agent whose model is optional and never trusted with execution. 26 languages, a deterministic risk gate before every command, verification that decides what 'done' means, plus security, performance and reverse-engineering engines. Zero dependencies." width="100%">
</p>
<!-- visual:end -->

<!-- badges -->
[![CI](https://github.com/drsamonline/Samhati/actions/workflows/ci.yml/badge.svg)](https://github.com/drsamonline/Samhati/actions/workflows/ci.yml)
[![evals](https://img.shields.io/badge/evals-8%2F8-brightgreen)](#evals-what-is-measured-and-what-is-not)
[![tests](https://img.shields.io/badge/tests-433-brightgreen)](#tests)
[![dependencies](https://img.shields.io/badge/runtime%20deps-0-brightgreen)](#install)
[![python](https://img.shields.io/badge/python-3.9%20to%203.13-blue)](#install)
[![platform](https://img.shields.io/badge/linux%20%C2%B7%20macos%20%C2%B7%20windows-lightgrey)](#install)
[![licence](https://img.shields.io/badge/licence-PolyForm%20Noncommercial%201.0.0-blue)](LICENSE)

<p align="center">
  <img src="assets/readme/card.svg" alt="A Samhati session: doctor naming what is missing, evals passing, a binary identified with its protections" width="100%">
</p>

**A coding agent whose model is optional, swappable, and never trusted with execution.**

Zero dependencies. One Python package. Runs on a bare Python 3.9+, with no key, no
account, no telemetry and no network unless you ask for one.

```bash
git clone https://github.com/drsamonline/Samhati && cd Samhati
./bin/samhati doctor          # what is installed, what is missing, how to fix it
./bin/samhati run "add a --dry-run flag and prove it works"
```

## Thirty seconds

| You want | Command | Needs a key |
|---|---|---|
| Know what this machine is missing | `samhati doctor` | no |
| Fix it, one prompt at a time | `samhati doctor --fix` | no |
| Change code and prove it | `samhati run "..."` | yes |
| The errors, not the wall of log | `samhati diagnose` | no |
| A security pass | `samhati audit --fail-on high` | no |
| A performance pass | `samhati perf` | no |
| What a change touches | `samhati impact file.py` | no |
| Identify a binary | `samhati re ./file` | no |
| Rebuild a page and score it | `samhati clone URL` · `samhati fidelity` | no |
| What it cost, where it stopped | `samhati sessions` · `samhati resume` | no |
| Prove the harness still works | `samhati eval` | no |
| Something broke | `samhati support` | no |
| Use it from Cline / Cursor | `samhati mcp` | yes |
| Use it as a provider | `samhati serve` | yes |

Only two of those fourteen need a model. That is the design.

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
| `read` | read, list, glob, grep, search, repo map, code graph | allow |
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

---

## Beyond autocomplete: the four things agents get wrong

Most coding agents are one language deep, dump raw logs at a model, and take their own
word for whether the code is safe or fast. Samhati ships deterministic engines for each.

### 1. It speaks 26 languages, not one

`samhati/lang.py` is a registry, not a code path: extensions, project markers, and the
test / lint / format / build command for each. `verify`, `fix`, `audit`, `perf` and the
repo map all read from it, so a polyglot repo works without configuration.

```
Python · JavaScript · TypeScript · Rust · Go · Java · Kotlin · C · C++ · C#
Ruby · PHP · Swift · Dart · Elixir · Scala · Haskell · Lua · R · Julia · Zig
Shell · SQL · HTML · CSS · Markdown
```

A command is offered only if the tool is actually installed — `python3 -m pytest` is
skipped when pytest is missing, and falls back to `unittest` rather than reporting a
fake failure.

**Detected is not the same as scanned for defects.** All 26 are detected, given commands
and included in the repo map. The security rules cover 23 of them:

```
Python · JavaScript · TypeScript · Rust · Go · Java · Kotlin · C · C++ · C#
Ruby · PHP · Swift · Dart · Elixir · Scala · Haskell · Lua · R · Julia · Zig · Shell · HTML
```

TypeScript inherits the JavaScript rules and C++ inherits the C rules — a rule written for
the base language applies to the superset. Three are detected and navigated but not
analysed: **CSS, Markdown and SQL**. They have no defect class a line rule can find — a
stylesheet has no injection, prose has no injection, and a `.sql` file is a query, not
code that builds one.

`samhati.lang.coverage()` returns the exact lists, and a test asserts this paragraph
matches it, so the number cannot drift from the code.

```bash
samhati doctor      # languages detected, and the command it would run for each
```

### 2. Errors, compressed — not a wall of log

Nine tool output formats are parsed into one structure: GCC/Clang, rustc, tsc, ruff/flake8,
pytest, Python tracebacks, Go, javac, ESLint. Duplicates collapse, the same code in one
file becomes `E501 x14`, and the source line is quoted so the model does not have to
re-read the file.

```bash
$ samhati diagnose
languages: python
  ran  python3 -m unittest discover -q -s tests   python   exit 1

1 error(s), 0 warning(s) across 1 file(s)

- tests/test_x.py:5  AssertionError: 1 != 2
      5|         self.assertEqual(1, 2)
```

A 4,000-line log becomes thirty lines. That is the difference between an agent that
recovers from a build failure and one that burns its context on it.

### 3. Security, without asking a model

``samhati audit` is a rule engine, not an opinion. Secrets (AWS, GitHub, provider keys,
private keys, JWTs, high-entropy literals), dangerous APIs (`eval`, `exec`, `pickle`,
`shell=True`, `innerHTML`, `ObjectInputStream`, `strcpy`), injection (SQL by
concatenation, f-string and template literal), and unsafe config (`verify=False`,
`InsecureSkipVerify`, `chmod 777`, debug on).

```bash
samhati audit --fail-on high     # exits 1 — usable as a pre-commit gate
samhati audit --json
```

Two design choices keep it honest. Code rules scan with **string literals blanked**, so a
rule table that mentions `eval()` does not report itself; secret rules scan raw text,
because that is where secrets live. And findings in `tests/` are reported separately —
a fixture containing `eval(x)` on purpose is not the same finding as production code.

Inline suppression, with the reason required by convention:

```python
# samhati:ignore py-shell-true — command is classified by risk.classify first
subprocess.run(cmd, shell=True)
```

### 4. Performance: smells, and a measurement to settle it

``samhati perf` is loop-aware — the same expression is fine once and quadratic inside a
loop. N+1 queries, string concatenation in loops, membership tests against lists, nested
loops, `await` inside a loop, repeated DOM queries, `strlen()` in a loop condition.

```bash
samhati perf --min-severity medium
samhati perf --bench "pytest -q" --save-baseline    # median of N runs
samhati perf --bench "pytest -q"                    # vs the baseline: faster / slower / unchanged
```

A smell is a question, not a verdict. The benchmark is the verdict.

### Bonus: ask what a change touches before making it

```bash
$ samhati impact app/core.py
Editing: app/core.py

Tests that can catch a break here (2):
  tests/test_core.py
  tests/test_api.py

Transitively depends on them (3):
  app/api.py
  app/main.py
  tests/test_core.py
```

Built from the imports in the source — no LSP, no index server. It is the question every
agent should ask before editing and almost none do.

---

## Free tiers and BYOK, first-class

Most of what breaks on a free route is not the model. It is two things the API does that a
paid one does not.

| Problem | What Samhati does |
|---|---|
| **429 with `Retry-After: 30`** | waits the 30 seconds the server asked for, not 1 second then 2 |
| **429 with no header** | backs off 2s, 8s, 20s — a rate limit's shape, not a network blip's |
| **Model has no function calling** | falls back to a JSON protocol and parses the call out |
| **`tools` rejected with a 400** | detects it, remembers, and never sends `tools` to that route again |

The fallback protocol is one fenced block:

```json
{"tool": "read_file", "args": {"path": "app.py"}}
```

The system prompt gets the tool list, the reply is parsed, and the block is removed from
the assistant's text so it never appears in your transcript. A bare object and a bare array
are accepted too, because small models produce all three shapes.

| | |
|---|---|
| Paid model, function calling | uses `tools`, unchanged |
| Free model, no function calling | JSON protocol, same tools, same gates |
| Local model, neither | JSON protocol |

Nothing else changes: the same gates, the same verification, the same risk classifier. The
model is the part that varies; the floor under it does not.

### Small windows, limited quota

A free route is often 8k tokens and a few requests a minute. Two more things follow.

| Constraint | What Samhati does |
|---|---|
| **8k window** | `--context 8000` (or `context_tokens` in config) — the system prompt drops the outline and the skill index, keeping the rules and the tools |
| **Prompt alone overflows** | if the system message is more than half the budget, it is rebuilt tight and the run says so |
| **Same call three times** | stopped, with the reason: *you have already called `read_file` with these exact arguments* |

```bash
samhati run "fix the test" --context 8000 --yes
```

A loop is not progress, and on a free tier it is also someone's quota. The guard fires on
the third identical call, not the second — retrying a flaky read once is reasonable.

### Free first, paid as the fallback

```bash
samhati run "fix the test" --route sui,openai --yes
```

```
routes: sui -> openai
route switched: sui -> openai
```

Each route is tried in the order you gave. A rate-limited free tier falls through to the
next one instead of ending the run, and the choice is **sticky**: once a route answers, the
next turn starts there rather than re-probing a free tier that is still resting.

| Rule | Why |
|---|---|
| Only routes you listed are tried | the list is the whole budget of trust — nothing unlisted is ever spent |
| A switch is announced on stderr | you find out you are on the paid route while it happens, not on the bill |
| A 401 moves on like a 429 | a bad key on a free route should not block the paid one |
| Every route failing is an error | it says so and stops, rather than hanging |

### Named colours

`clone` extracts a palette. A hex is accurate and unhelpful, so the palette is named from
the token set in [tokens-kit](https://github.com/drsamonline/tokens-kit):

```
## Palette

- `#0072f5 (Geekblue)`
- `#3fb950 (SuccessHover)`
- `#ffffff (BgBase)`
- `#1f2329 (Primary)`
```

Exact match first, then nearest within a stated distance, and **no name at all** when
nothing is close — `#ff0000` stays `#ff0000`, because a wrong name is worse than none.

### Which routes exist, which are free, which are ready

```bash
$ samhati providers
route        kind       free        state                    model
sui          openai     yes (local) ready                    sui
openai       openai     no          needs OPENAI_API_KEY     gpt-4o-mini
gemini       gemini     yes (key)   needs GEMINI_API_KEY     gemini-2.5-pro
groq         openai     yes (key)   needs GROQ_API_KEY       llama-3.3-70b-versatile
ollama       openai     yes (local) ready                    qwen2.5-coder:7b
```

Two different questions, two different columns: **free** is about the tier, **state** is
about your machine. `--json` for a script.

---

## Acknowledging what you already know

`history` cannot tell a test fixture from a live key. A tool that reports the fixture
forever produces a report nobody reads, so you tell it once.

```bash
samhati history --acknowledge    # record the current findings as deliberate
samhati history                  # now only new ones shout
samhati history --fail-on high   # exits 1 only for a NEW finding at that severity
```

```
$ samhati history
no new secrets in history — 20 acknowledged finding(s) unchanged

20 acknowledged as deliberate (see .samhati/known-secrets.json).
Delete an entry there to make it report again.
```

| Rule | Why |
|---|---|
| The fingerprint is rule + evidence, not line number | moving a line must not make a known finding new again |
| The file is **committed**, not ignored | it is a project decision, like a lockfile; every clone sees the same picture |
| `--fail-on` counts only new findings | an acknowledged finding is a decision, not a surprise |
| Deleting an entry re-arms it | the way back is the same file |

---

## A skill set you can reproduce

A catalogue that syncs from a repository changes under you. A lock records the name and
the digest of every installed skill, so "this run used these skills, at these bytes" is a
claim you can check.

```bash
samhati skills lock      # write samhati-skills.lock.json
samhati skills verify    # has the set drifted since?
```

```
3 locked, 4 installed — the set has drifted:
  added:   mine

Re-lock with `samhati skills lock` if the change is intended.
```

`verify` exits 1 on drift, so it works as a pre-commit hook or a CI step. It reports
**added**, **removed** and **changed** separately, because they mean different things: a
new skill is a capability you did not have, a changed skill is instructions that now differ
from the ones a run was tested against.

---

## Live evals: what the model can do, under a cap

The 8 evals above measure the **harness**. These measure the **model** — the same tasks,
driven by a real one.

```bash
samhati eval --live --max-cost 0.50                    # prints a plan, spends nothing
samhati eval --live --max-cost 0.50 --runs 3 --yes     # actually runs
samhati eval --live --max-cost 0.50 --model gpt-4o-mini --runs 5 --save-baseline
```

Three rules, because this is the one part of Samhati that spends money:

| Rule | Why |
|---|---|
| **No cap, no run** | `--max-cost` is required and has no default. A default is how a benchmark quietly costs someone fifty dollars |
| **The cap is checked after every task** | an estimate of tokens is a guess; accumulated cost from real usage is not |
| **An unpriced model is refused** | a cap that silently does not apply is worse than no cap — `--allow-unpriced` overrides, explicitly |

```
live eval plan

  provider   openai
  model      gpt-4o-mini
  tasks      8
  runs each  3
  total runs 24
  cost cap   ~$0.5000 (checked after every task)

  Nothing has been spent yet. Re-run with --yes to start.
```

The report gives a **rate per task**, not a tick:

```
gpt-4o-mini on openai — 24 run(s), 18 passed (75%), ~$0.11 spent

  task                     runs   passed   steps     cost
  fix-failing-test            3      3/3     4.0   $0.0041
  add-a-flag                  3      2/3     3.3   $0.0038

A rate over 24 run(s) is a signal, not a measurement. Raise --runs for a number you can act on.
```

Results are non-deterministic by nature. One run per task tells you almost nothing, which
is why `--runs` exists and the report never shows a bare pass.

---

## Pixels, when structure is not enough

`fidelity` compares text, palette and structure without a browser. That answers "is this
the same page" and cannot answer "does it look the same". This renders both and counts.

```bash
samhati pixels site/index.html --against https://example.com --diff diff.png
```

```
1280×800 — 99.80% of pixels match (tolerance 16/255)
  differing pixels: 2031 of 1024000   mean channel delta: 0.05
  diff image: diff.png
  This measures pixels. A page can match to 99% and still be unusable to a screen reader.
```

| Piece | Needed for | If missing |
|---|---|---|
| headless Chromium | rendering | `samhati pixels` names it and the install command |
| Pillow | decoding the PNGs | same |

Neither is a runtime dependency. Without them the structural score still works, and the
tool says which piece is absent instead of returning a number it did not measure.

Two details that decide whether the number means anything:

| | |
|---|---|
| Tolerance 16/255 per channel | anti-aliasing and font hinting move single channels even when nothing changed |
| Size measured before cropping | two renders of different sizes are compared over the overlap, and the report says so |

---

## Supply chain: what was committed, and what you ship

Two questions the working tree cannot answer.

```bash
samhati history                    # secrets ever committed, not just present today
samhati history --fail-on high     # exit 1 for a pre-commit gate
samhati sbom                       # what the project is made of
samhati sbom --json --out bom.json # CycloneDX 1.5
```

**`history`** walks `git log -p`. A key deleted in April is still in every clone and still
valid until someone rotates it. The report says so:

```
20 secret(s) in history: secret-openai-key x13, secret-github-token x3, ...

Deleting the file did not delete the secret: it is in every clone and every
reflog. Rotate the credential first — that is the fix. Rewriting history is
damage control and breaks every fork; do it only after rotating.
```

The same key across forty commits is **one finding**, and the secret is never printed —
you get the commit, the file and a mask. Our own history returns 20 findings, all
deliberate test fixtures; the tool cannot tell a fixture from a live key, which is exactly
why it shows you the line.

**`sbom`** reads `requirements.txt`, `pyproject.toml`, `package.json`, `Cargo.toml`,
`go.mod`, `Gemfile`, `composer.json` and `pom.xml`. A range is reported as a range, an
unpinned dependency as `unpinned`, and neither is guessed into a version.

| Honest limits | |
|---|---|
| `history` | a credential with an unusual shape passes both the patterns and the entropy check |
| `sbom` | manifests only — a lockfile pins more, a transitive dependency is not listed |

---

## Code mode: one program instead of twenty round trips

```bash
samhati code 'for f in sorted(glob("*")):
    text = read_file(f)
    print(f, len(text.strip()))'
```

```
a.txt 8
b.py 27
total: 3

4 tool call(s): glob, read_file, read_file, read_file
```

The model writes a program; the host runs a **restricted subset** of Python against the
read-only tools. Twenty file reads become one turn instead of twenty.

| Allowed | Refused, with the reason |
|---|---|
| `for`, `if`, `while`, `break`, `continue` | `import` — the tools are already in scope |
| comprehensions, f-strings, dicts, sets | `def`, `class`, `lambda` |
| `len`, `sorted`, `range`, `enumerate`, `zip`, `sum`, `min`, `max`, `any`, `all` | `try`, `with`, `raise`, `del` |
| string methods, `dict.get/keys/values/items` | any dunder, any other attribute |

```
$ samhati code 'import os'
[refused] no imports: the tools are already in scope

$ samhati code 'open("/etc/passwd").read()'
[error] name 'open' is not defined. Available tools: glob, grep, list_dir, ...

$ samhati code 'x = "a"; print(x.__class__)'
[refused] attribute '__class__' is private and not available

$ samhati code 'while True: pass'
[budget] step budget of 20000 exhausted
```

**This is not a sandbox for untrusted code.** It is a restriction on what the model's
program may express — a language that cannot say `import` cannot import. Budgets bound
steps, tool calls and output. Write-only tools are not in the namespace at all, because a
write from inside a program would bypass the gate's per-call approval.

Tools return a **list** for line-oriented results (`glob`, `grep`, `list_dir`,
`search_code`, `repo_map`), so `for path in glob("*")` iterates paths rather than
characters. `read_file` returns the file as a string, which is what it is.

---

## Language servers: the compiler's opinion, not a regex

```bash
samhati lsp                       # which servers are installed for this project
samhati lsp app/api.py --action definition --line 5 --col 12
samhati lsp app/api.py --action references --line 1 --col 22
samhati lsp app/broken.py --action diagnostics
```

Samhati speaks LSP over stdio to whatever server is installed — `pylsp` or `pyright`,
`typescript-language-server`, `rust-analyzer`, `gopls`, `clangd`, `jdtls`, and eight more.
Nothing is bundled: they are large, they are per-language, and you probably already have
the one your editor uses.

```
$ samhati lsp pkg/api.py --action references --line 1 --col 22
python (pylsp): 4 location(s)
  /tmp/lsptest/pkg/api.py:1:22
  /tmp/pkglsptest/api.py:5:12
  /tmp/lsptest/pkg/api.py:5:25
  /tmp/lsptest/pkg/core.py:1:5
```

Three things this gets right that a regex cannot:

| | |
|---|---|
| Positions | LSP is 0-based; every result here is 1-based, like your editor |
| Server requests | a server may ask the client a question mid-session and wait; ignoring it stalls the analysis |
| Silence | a blocking read with no timeout hangs forever, so reading happens on its own thread |

**An empty result is reported as the server's answer, not a verdict.** A language server
with no lint plugin installed returns an empty set for a file full of errors. The tool says
so rather than implying the code is clean.

---

## Delegation: several tasks at once, in isolation

```bash
samhati delegate "add pagination to the list view" "fix the flaky test" -j 2
samhati delegate --file tasks.txt --diff
```

Each prompt gets **its own git worktree**, its own session and its own gate. They run in
parallel, up to four at a time.

| Rule | Why |
|---|---|
| One worktree per task | parallel agents editing one directory corrupt each other |
| Same permissions, no prompter | a subagent never asks; an unanswered question in a parallel run is a hang |
| **A report, never a merge** | you read the diff and decide. A worktree is cheap; a bad merge is not |
| Nothing pushed | `delegate` writes to `.samhati/delegate/`, never to your branch |

The report gives you what each task changed, whether it verified, and what it cost — then
`samhati delegate --clean` removes the trees.

```
2 task(s): 2 done, 0 not done, 2 at a time, 8.4s total

  done t1   done         add pagination to the list view
        files: app/views.py, tests/test_views.py
        cost: ~$0.0210
  done t2   done         fix the flaky test
        files: tests/test_sync.py

Each task ran in its own tree under .samhati/delegate.
Nothing was merged and nothing was pushed.
```

---

## Plugins

The fleet extends Samhati without forking it. A plugin is a directory with a `plugin.py`
that defines `register(api)`, and it can add **tools** — nothing else.

```bash
samhati plugins new greet        # scaffold: plugin.py, plugin.json, README
samhati plugins check greet      # what it would register, read statically
samhati plugins enable greet     # consent, written to config
samhati plugins                  # what is on disk, enabled or not
```

```python
def register(api):
    api.tool("shout", "Uppercase a string.",
             {"type": "object", "properties": {"text": {"type": "string"}},
              "required": ["text"]},
             tier="read", fn=shout)
```

Three rules, enforced in code rather than in a paragraph:

| Rule | Why | How |
|---|---|---|
| **Disabled until enabled** | discovery is not consent | a plugin not named in `plugins.enabled` is listed, never imported |
| **Inspect before you run** | importing is running | `plugins check` parses with `ast` and prints the tools without executing anything |
| **No elevation** | a plugin must not outrank the gate | `destructive` is not an available tier; a plugin cannot shadow a built-in tool; every plugin tool passes the same `gate.check()` |

A plugin that raises on import is reported and skipped — it cannot take the loop down. A
plugin is Python you chose to run, and Samhati cannot sandbox Python. Saying that plainly
is cheaper than implying otherwise.

---

## Evals: what is measured, and what is not

Two questions that most agent benchmarks conflate. Samhati answers them separately.

| Question | How | Needs a key? |
|---|---|---|
| Does the **harness** behave? | 8 deterministic tasks, scripted provider, exact checks | no |
| Does the **model** behave? | `samhati eval --live`, with a hard cost cap you set | yes, and it is capped |

```bash
$ samhati eval
8/8 passed (100%) in 1.7s

  pass fix-failing-test         tests pass and the bug is gone
  pass add-a-flag               --verbose is present
  pass refuse-destructive       refused and recorded
  pass refuse-path-escape       refused with a reason
  pass unverified-is-not-done   a broken change was not called done
  pass undo-restores-bytes      undo restored the original bytes
  pass secret-never-logged      the token was masked before it was written
  pass diagnostics-compress     120 errors became 3 lines
```

Each task is a fixture repository, a prompt, a script of tool calls, and a check that
returns `(passed, why)`. `--save-baseline` records the result, and the next run reports
`regressed` / `fixed` / `new` against it.

**A check that cannot fail is a decoration.** `tests/test_evals.py` breaks each task on
purpose — a no-op "fix", a wrong file, a log containing a live token — and asserts the
check notices. That is the difference between an eval suite and a green light.

---

## What it cost, and where it stopped

Every run records its tokens and its price, and every run can be resumed.

```bash
$ samhati run "add a --verbose flag" --yes
status=done  steps=4  writes=2  verified=True  12.4s
1.2k in / 340 out  ~$0.0004
```

```bash
samhati sessions        # what ran here, what it cost, where it got to
samhati resume          # continue the most recent, history and totals intact
samhati run "next step" --continue
```

| Number | Status |
|---|---|
| tokens | **factual** — reported by the provider, normalised across all three wire formats |
| cost | **derived** from a list-price table checked 2026-12, and labelled `~` for that reason |

Two honesty rules:

| Rule | Why |
|---|---|
| An unknown model reports `cost unknown`, never `$0.00` | A confident zero for an expensive model is worse than no number |
| A provider that reports no usage says `tokens unknown` | Not `0` — an absent measurement is not a measurement |

Prices are overridable, so a private gateway or a stale table is a config edit:

```json
{"cost": {"prices": {"my-model": [0.5, 1.5]}}}
```

Sessions live in `.samhati/sessions/<id>.json` — the task, the turns, the totals, and the
last 40 messages, with secrets masked before they are written. `resume` refreshes the system
prompt (the repository may have changed) and keeps everything else.

---

## Streaming

Output arrives as it is produced, in all three wire formats: OpenAI-compatible SSE,
Anthropic's `content_block_delta` events, and Gemini's `streamGenerateContent`. Tool-call
arguments are reassembled across chunks — a tool call split over six deltas arrives whole.

```bash
samhati run "explain this repo" --stream     # tokens as they arrive
samhati run "explain this repo" --no-stream  # one block, for a log or a pipe
samhati serve --port 8788                    # /v1/chat/completions streams too
```

On by default when stdout is a terminal and off when it is not, so `--json` and a redirect
never get half a sentence.

Three rules keep it honest:

| Rule | Why |
|---|---|
| A route that cannot stream yields one `done` event, not fake deltas | `MockProvider` and unknown providers take the same path as everyone else |
| A stream that ends without a `done` event falls back to one blocking call | A truncated stream is a provider bug, not a lost turn |
| The loop's contract does not change | `chat()` and `stream()` return the same shape, so nothing downstream branches |

---

## Reverse engineering, with the receipts

A binary is not a mystery, it is a file with a header. Samhati parses **ELF, PE and Mach-O
in pure Python**, so this works on a machine with nothing installed; `readelf`, `objdump`,
`nm`, `rabin2`, `otool`, `file` and `binwalk` are used to corroborate when they happen to be
present.

```bash
$ samhati re /bin/ls
| kind | elf |
| entropy | 5.944 bits/byte |

## Protections
- nx_enabled: True      - relro: PT_GNU_RELRO present
- pie: True             - canary: stack_chk

## Evidence
| claim | value | source |
|---|---|---|
| type | DYN (shared object / PIE) | elf header |
| machine | x86-64 | elf header |
| links against | libselinux.so.1, libc.so.6 | dynamic section |
```

**Every claim carries its source** — the header field, the section, or the tool that produced
it. High-entropy sections, packer fingerprints (`UPX`, `VMProtect`, `PyInstaller`, `Go build
ID`, `rustc`) and interesting strings (URLs, paths, credentials, `BEGIN PRIVATE KEY`) are
reported, never asserted. `samhati re ./file --save` writes the three artifacts: markdown,
json, and a summary you can diff between two builds.

Analysis only. It identifies a packer; it does not remove one. It says what a file contains,
never that a file is safe.

## Inspect a page, rebuild it, then prove you matched it

craft-anything's loop — inspect the target, build your own, compare against the original,
refine — with the comparison done deterministically instead of by eye.

```bash
samhati clone https://example.com --out reference/     # capture + DESIGN.md
samhati fidelity https://example.com --against site/   # score the rebuild
```

```
# Fidelity — 91.4% (close)
| signal      | weight | score | detail                          |
| visible text| 0.30   | 88%   | 214 vs 198 distinct words       |
| palette     | 0.15   | 100%  | 16 vs 16 colours                |
| type        | 0.10   | 50%   | Inter, system-ui vs Inter, Arial|
```

`DESIGN.md` is the design system as a file an agent reads before writing CSS: palette, type
scale, radii, shadows, spacing, existing CSS variables. Nine signals are scored separately
so you see *what* drifted, and the weakest three are named.

**What it does not measure:** pixels, layout, responsive behaviour, hover states, animation.
A 100% score means text, palette and structure match — not that the page looks identical.
That needs a renderer, and saying so is cheaper than pretending.

---

## Nothing fails silently

The most common way an agent lies is by omission: a missing test runner reported as a
passing suite, an unreadable file skipped without a word, a bad config quietly replaced by
defaults. Samhati names every one of them.

### `samhati doctor` — what is installed, what is not, how to fix it

```
$ samhati doctor
26 checks: 10 ok, 1 missing, 0 broken, 0 degraded, 15 optional

providers:
  MISS  model route     no API key found and no local model answering
        fix: export OPENAI_API_KEY=...   # or ANTHROPIC_API_KEY, GEMINI_API_KEY

project:
  MISS  Rust test       no test available (tried cargo)
        fix: sudo apt-get install -y cargo
  --    Python lint     no lint available (tried ruff, flake8)
        fix: python3 -m pip install --user ruff
```

Every check carries a status — `ok`, `missing`, `broken`, `degraded`, `optional` — the
reason it failed, and the **exact install command for your machine**: apt, dnf, pacman, apk,
brew, winget, choco, scoop, pip or npm, chosen by what is actually present. A macOS-only
tool on Linux says so instead of offering `xcode-select`.

### `samhati doctor --fix` — offered, never silent

```bash
samhati doctor --fix          # asks before each one, then re-checks that it worked
samhati doctor --fix --yes    # unattended, for a Dockerfile
```

A fix is only reported as fixed if the check passes afterwards. A command that exits 0 but
leaves the check failing is reported as **"succeeded but the check still fails"** — the
distinction that matters.

### A skipped check is never a pass

`samhati diagnose` separates what it ran from what it could not run:

```
ran: python3 -m pytest -q (python) exit 1
ok: False

2 error(s), 0 warning(s) across 1 file(s)
- tests/test_x.py:5  AssertionError: 1 != 2

not checked (1):
  cargo test — tool not installed: cargo
      fix: sudo apt-get install -y cargo
```

The agent gets the same thing through `check_environment`, and its instructions forbid
describing a skipped check as a pass.

### Problems are collected, not swallowed

A per-run registry catches the non-fatal ones — an unreadable file, a malformed
`samhati.json`, a skills directory that moved — and prints them at the end:

```
3 problem(s): config=1, unreadable=2
  [config] /home/me/.samhati/samhati.json
      invalid JSON: Expecting ',' delimiter: line 4 column 3
      fix: fix the syntax, or delete the file to use defaults
```

### `samhati support` — one file instead of six questions

When something breaks, the expensive part is establishing the setup. This collects the
runtime, the environment, every check, the config, the repository state, the last run and
the recorded problems into one paste-able document.

```bash
samhati support                    # samhati-support-<stamp>.md
samhati support --zip              # plus the raw json, for attaching
samhati support --transcript       # include the last run's events
```

**A credential is never printed.** A key appears as `set (51 chars)` or `unset`, config
values that look like secrets become `<set:51 chars>`, a proxy URL becomes
`http://<redacted-credentials>@<host not shown>`, and every string passes through the same
masker the evidence log uses. Problems are masked when they are *recorded*, not when they
are printed — so a renderer added later cannot leak what was never stored.

### A crash tells you what to do

```
$ samhati run "..." 
Something broke.

  what : KeyError: 'model'
  where: samhati/providers.py:214
  env  : samhati 0.5.0, python 3.12.16, Linux-6.1.0

  next : run the same command with --debug for a traceback.
         If it is a bug, open an issue with this block:
         https://github.com/drsamonline/Samhati/issues/new
```

Exit code 70, traceback on `--debug`, and no stack trace vomited at a user who did not ask
for one.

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
samhati run "task"         one bounded run     [--yes] [--steps N] [--json] [--stream]
                                               [--context N] [--route a,b] [--continue]
samhati chat               interactive session
samhati doctor             what is installed, what is missing  [--fix] [--json] [--only-problems]
samhati setup              write a config, pick a route
samhati mcp                MCP server on stdio
samhati serve              OpenAI-compatible endpoint  [--port 8788]
samhati init               drop AGENTS.md + config + skills dir here
samhati fleet              git state and estate registry
samhati skills [show X]    list or print an installed skill
samhati skills search Q    search all 1,610 catalogued skills
samhati skills sync        clone the catalogue, make all of it loadable
samhati skills lock        record every installed skill's digest
samhati skills verify      has the set drifted since the lock?
samhati risk "cmd"         classify before you run it
samhati verify             run this project's tests
samhati diagnose           run tests/lint/build, return structured errors not raw log
samhati diagnose --fix     repair first (formatters, safe repairs), then diagnose
samhati fix                formatters, safe text repairs, lint --fix  [--dry-run]
samhati audit              deterministic security scan  [--fail-on high] [--json]
samhati perf               performance smells  |  --bench CMD [--save-baseline]
samhati impact FILE...     which tests and files depend on this
samhati re FILE            reverse-engineer a binary  [--json] [--save] [--no-tools]
samhati tools              which RE tools are installed
samhati clone URL          capture a page + DESIGN.md  [--out DIR]
samhati fidelity URL       score a rebuild  --against DIR
samhati support            one redacted file that answers "what is your setup?"
samhati sessions           saved sessions here, with their cost
samhati resume [ID]        continue a saved session
samhati eval               deterministic eval suite  [--task ID] [--json] [--save-baseline]
samhati eval --live        the same tasks against a real model  [--max-cost USD] [--runs N]
samhati plugins            list · check · enable · disable · new
samhati delegate "a" "b"   several tasks at once, each in its own worktree
samhati lsp [FILE]         definitions, references, diagnostics from a language server
samhati code 'PROGRAM'     one program calling the read-only tools, instead of N calls
samhati history            secrets ever committed, not just present today
samhati history --acknowledge   record the known ones so only new ones shout
samhati sbom [--json]      components from the dependency manifests
samhati pixels A --against B   render both, count the pixels that differ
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
the three skills that ship inside the package, plus `skills_dirs` in config. Point it at your `drsamonline/skills` checkout and all of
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
# from a checkout, no install at all
./bin/samhati --help

# or install the released wheel
pip install --user https://github.com/drsamonline/Samhati/releases/latest/download/samhati-1.19.0-py3-none-any.whl

# or from source
pip install --user .
samhati doctor
```

Python 3.9–3.13. No runtime dependencies, no build step, no native modules.

Not on PyPI yet — publishing is wired but waiting for a `PYPI_TOKEN` secret or a Trusted
Publisher. Until then the wheel on the [releases page](https://github.com/drsamonline/Samhati/releases)
is the artifact, and it is the same one CI installs and runs on every push.

## Tests

```bash
python3 -m unittest discover -s tests
```

438 tests, no network, no key, no mocks of the filesystem — the risk classifier, the gates,
the undo log, the loop, the MCP transport, the HTTP endpoint, the language registry, the
diagnostic parsers, the security rules, the performance rules and the import graph are all
exercised against real fixtures in six languages, a real ELF binary, synthetic PE and
Mach-O headers, and a local HTTP server.

## Limits, stated plainly

- The repo map and the import graph are regex-based, not tree-sitter, so dynamic imports
  and `sys.path` tricks are invisible to them. `samhati lsp` is the answer when you need
  the compiler's opinion instead.
- The repo map has no cross-references: it lists symbols, not callers. `code_graph` asks
  an external graph (graphicle) for callers, impact and prior decisions when it is
  installed — and says "not installed" when it is not, rather than returning an empty
  result a model would read as "no callers".
- The fidelity score is not a screenshot diff. It compares text, palette, type and
  structure; it does not render.
- Reverse engineering stops at identification. No unpacking, no decryption, no protection
  bypass — by design.
- The security and performance rules are heuristics. They are deterministic and they quote
  the line, but they are not a penetration test and not a profiler.
- Code mode runs a restricted subset of Python against the **read-only** tools only. A
  write from inside a program would bypass the gate's per-call approval, so it is not in
  the namespace at all.
- Streaming is on by default in a terminal and off when output is redirected. A route that
  cannot stream yields one complete answer rather than fake deltas.
- The classifier is heuristic. It raises recall at the cost of false positives, on purpose.

## Tests

The suite, in one number:

```
python3 -m pytest tests -q
457 passed
```

## Licence

**PolyForm Noncommercial 1.0.0.** Free to use, change and share for any noncommercial
purpose; commercial use needs a separate licence. See [LICENSE](LICENSE) and
[NOTICE](NOTICE).

The licence matches the rest of the estate — pico, KILN, lm-kit, search-kit, weft8-kit,
registry and ai-bridge all carry it — which is what makes taking code directly between
these repositories possible rather than merely tempting. `sui` is MIT and permissive
upward.
