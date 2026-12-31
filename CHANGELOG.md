# Changelog

## Unreleased

### Fixed — the stdlib-only gate's Python 3.9 fallback list was missing `dataclasses`

`scripts/stdlib_only.py` reads `sys.stdlib_module_names` when the interpreter has it (3.10+)
and falls back to a hand-kept list on 3.9, the only job that ever reads that list. `dataclasses`
— standard library since 3.7, imported at `samhati/approval.py:40` — was not in it, so the 3.9
job failed with `required third-party imports found: 1` on the commit that added the import (run 52948268542,
2026-12-31; the other seven jobs were green).

`dataclasses` is added, and `--selftest` now runs the same scan against the fallback list on
every interpreter, so a module missing from it is caught on 3.12 instead of on the 3.9 job. CI
runs `--selftest` in the same step group. Mutation: removing `dataclasses` again turns
`--selftest` red and names `samhati/approval.py:40`.

### Added — `code_graph`: callers, impact and prior decisions, from an external graph

The repo map lists symbols per file. It has never answered "who calls this", because a
caller graph needs an index that survives edits — a different program's job.

`code_graph` asks [graphicle](https://github.com/graphicle-ai/graphicle) over its JSON CLI:
`context` for what the graph knows about a file, `ask` for a grounded answer with citations
to file and line, `graph` for the dependency view, `status` and `sync` for the index itself.

Two decisions worth stating:

- **Tier is `read`.** The binary is asked questions and its answers are printed. It is never
  given a write path, so there is nothing for the gate to escalate.
- **A missing binary is a sentence, not an empty result.** Without graphicle installed the
  tool says so and names the fallbacks (`repo_map`, `grep`). An empty result would read to a
  model as "no callers", and a model that believes a function has no callers will change its
  signature anyway. Five tests cover that path, including the empty-stdout case.

## 1.19.0 — 2026-12-06

Rules for the languages that had none.

### Added — 26 rules across 12 languages

| Language | Rules |
|---|---|
| Shell | `curl … \| sh`, `eval`, `rm -rf $DIR` unquoted |
| C# | `BinaryFormatter`, SQL by concatenation, `Process.Start($"…")`, `MD5`/`SHA1` |
| Kotlin | WebView JavaScript on, `rawQuery` with `${}`, `AES/ECB` |
| Dart | cleartext `http://`, `badCertificateCallback`, unrestricted WebView |
| Lua | `loadstring`, `os.execute` with concatenation |
| Swift | WebView JavaScript, `try!` |
| Elixir | `String.to_atom`, `Code.eval_string` |
| Scala | `s"… $id"` in SQL — but not doobie's `sql"…"`, which binds |
| Julia | `eval` with interpolation |
| R | `eval(parse(text = …))` |
| Haskell | `unsafePerformIO` |
| HTML | `href="javascript:"`, `target=_blank` without `rel=noopener` |
| Zig | `= undefined` |

Coverage goes from 10 languages to **23**. CSS, Markdown and SQL stay out on purpose: a
stylesheet has no injection, prose has no injection, and a `.sql` file is a query rather
than code that builds one. A test asserts that list is exactly those three.

### Fixed — three things that made the new rules impossible

- **Every language was read as if `//` started a comment.** In shell, Python, Ruby, R and
  Haskell it does not, so every URL in every shell script was blanked before matching and
  `curl … | sh` could never fire. Comment markers are now per language.
- **Five languages could not be opened at all.** `.r`, `.jl`, `.hs`, `.scala` and `.zig`
  were mapped by `lang_of` but missing from the file reader, so "26 languages" was 21 in
  practice. `TEXT_EXT` is now derived from the language table.
- **A `chmod 777` rule was added twice** — a generic one already existed.

### Fixed — the README

It claimed three things that had shipped: no LSP integration, no streaming, no code mode.
It also said the live evals did not exist. All four statements were false and are now
correct.

## 1.18.0 — 2026-12-06

The 26-language claim, checked.

### Fixed — TypeScript had no rules

`lang_of("a.ts")` returned `typescript`, and every rule was written for `javascript`, so
**every JavaScript rule silently skipped every `.ts` and `.tsx` file**. In one estate that
is 8 repositories, and it found nothing in any of them.

`lang.family()` now maps a language to the languages whose rules apply to it: TypeScript
inherits JavaScript, TSX inherits both, C++ inherits C. Rules are matched through the
family, in both the security and the performance scanner.

### Fixed — `innerHTML = ''` was XSS

The literal guard was a regex lookahead, and `\s*` backtracks: given `= ''`, the engine
gives back a space, the guard passes, and a constant string is reported as injection. It
is now a code check on the raw line, inside the line loop — where `n` is the current line
and not a leftover from the previous loop.

### Fixed — the claim itself

The README said 26 languages as though all 26 were analysed. They are all **detected**,
given commands and included in the repo map; **10** have security and performance rules.
`samhati.lang.coverage()` computes that list, and a test asserts the README matches it, so
the number cannot drift from the code.

### Measured on real repositories

| Repo | Before this release | After |
|---|---|---|
| kinemorph (TypeScript) | 2 findings, both wrong | **1** finding, real |
| TTB (JavaScript) | 11 | 11 |
| HMS (Python + JS) | 129 | 134 — the extra are in `.ts` files never scanned before |

## 1.17.0 — 2026-12-06

Three more repositories: Rust, TypeScript and C.

TTB and HMS found four bugs. Trestle (Rust, 12 Windows tools), kinemorph (TypeScript, a
browser animation studio) and volumen (C, a Lynx fork) found four more, and one pattern
that repeats.

### Fixed — the same mistake, four times

A keyword is not a statement, and an identifier is not a builtin.

| Rule | Was flagging | Now |
|---|---|---|
| `sql-fstring` | `print(f"updated {n} files")` — the word *updated* | needs `SELECT … FROM`, `UPDATE … SET`, `INSERT INTO`, `DELETE FROM` |
| `secret-high-entropy` | 40 npm `sha512-…` integrity digests in `package-lock.json` | lockfiles are skipped, and so is any `sha256-`/`sha384-` prefixed value |
| `rust-unsafe` | every `unsafe {` block: 82 identical lines in one file | one finding per file, with the count: *52 blocks in this file* |
| every rule | `new Function` inside three.js's `WebGLRenderer-Bizrl4Y9.js` | hashed bundles are skipped — nobody can act on a finding in a file they did not write |

### The numbers on those repositories

| Repo | Before | After | What remains |
|---|---|---|---|
| trestle | 84 findings | **9** | 9 files that use `unsafe`, counted |
| kinemorph | 42 findings | **0** | all 40 were npm digests; the 2 real ones were in a vendored bundle |
| volumen | 289 findings | 289 | real: 280 `strcpy`/`sprintf` in a Lynx fork |

Volumen is unchanged on purpose. A legacy C browser really does have 280 unsafe string
calls, and the shape report says so in nine lines.

## 1.16.0 — 2026-12-05

Run against someone else's repositories, which is where the bugs were.

Every engine had only ever been pointed at Samhati itself. Pointed at TTB (JavaScript,
591 utilities) and HMS (Python, FastAPI + a JS frontend), four things broke.

### Fixed — false positives

| Rule | Was flagging | Now |
|---|---|---|
| `sql-template-literal` | `` `Deleted session "${key}".` `` — the word *delete* is not SQL | needs `DELETE FROM`, `SELECT … FROM`, `INSERT INTO` or `UPDATE … SET` |
| `py-open-no-with` | `async function open(name)` and `await open('Loan/EMI')` in JavaScript | restricted to Python, where `open()` is the builtin |

### Fixed — gaps a monorepo exposed

- **`sbom` looked only at the repository root.** HMS keeps `backend/requirements.txt`;
  the tool said "no manifests found" for a repo with twenty dependencies. It now walks
  three levels and skips vendored directories.
- **A `[dependency-groups]` key was read as a package.** `dev = ["pytest>=8"]` produced
  components called `dev` and `package`. Only the quoted PEP 508 strings are parsed now.

### Changed — a 133-finding report

HMS returned 133 findings in 133 lines, which tells nobody anything. Past twenty findings
the report now leads with the shape — which rule, in which directory — and lists eight
examples. `--json` still has everything.

### The lesson, stated plainly

A rule tested only against the codebase that wrote it is tested against its own vocabulary.

## 1.15.0 — 2026-12-05

A fleet sweep, and one thing worth taking.

### Added

- **Named colours.** `samhati clone` reports `#0072f5 (Geekblue)` instead of a bare hex.
  The table is derived from **tokens-kit** (the Lobe UI token set, light mode) and vendored
  as `samhati/data/colours.json`; credited in `NOTICE`.
- Exact match first, then nearest within 24/441 of the RGB diagonal, and **no name at all**
  beyond that: a wrong name is worse than no name.

### Swept and not taken

211 repositories checked. `markdown-kit` solves streaming markdown rendering in JavaScript —
the idea (render what is finished, hold what could still change) is already how the
streaming loop behaves, and the code does not port. `search-kit` was already borrowed.
`volumen`, `knowledge` and `TOOLWORKS` overlap with things Samhati does itself. Nothing
else in the fleet is a coding-agent component.

### Fixed

- `diagnostics.compress` built a location string with `+=` inside a loop; it is one
  expression now, which is the same output without the question.

## 1.14.0 — 2026-12-05

Which routes exist, which are free, which are ready.

### Added

- **`samhati providers`** — every known route with two separate columns: **free** (the
  tier) and **state** (your machine). `--json` for a script.
- It names the environment variable to set and the free options in one line, so starting
  on a free tier is a lookup rather than a guess.

### Fixed

- The first version put "is it configured" under a heading called "free", which conflated
  two questions and truncated the variable name mid-word.

## 1.13.0 — 2026-12-05

Free first, paid as the fallback.

### Added

- **`--route a,b,c`** — several providers tried in order. A rate-limited free tier falls
  through to the next instead of ending the run.
- **Sticky selection**: once a route answers, the next turn starts there rather than
  re-probing a free tier that is still resting.
- **A switch is announced on stderr** while it happens, not discovered on a bill.
- A 401 moves on like a 429: a bad key on a free route does not block the paid one.

### The limit that makes it safe

Only routes you listed are ever tried. The list is the whole budget of trust — nothing
unlisted is spent, and every route failing is an error rather than a hang.

## 1.12.0 — 2026-12-05

Small windows, limited quota.

### Added

- **`--context N`** and `context_tokens`: the token budget for the whole transcript. Free
  routes are often 8k, not 200k.
- **A tight system prompt.** Under a 16k budget the outline and the skill index are
  dropped, keeping the rules and the tools. If the prompt alone is more than half the
  budget it is rebuilt tight at runtime, and the run says so.
- **A repeat guard.** The same tool with the same arguments three times is stopped with
  the reason, instead of spending a free tier's quota on a loop. It fires on the third
  call, not the second: retrying a flaky read once is reasonable.

### Why

A free tier imposes two constraints that a paid one does not: a small window and a small
number of requests. Both are now measured rather than assumed.

## 1.11.0 — 2026-12-05

Free tiers and BYOK, first-class.

### Fixed — the two things that actually break on a free route

- **`Retry-After` was ignored.** The client slept 1s then 2s while the server asked for 30,
  spending every attempt on the same wall. It now waits what the server said.
- **A 429 with no header backed off like a network blip.** It now backs off 2s, 8s, 20s —
  a rate limit's shape — and caps an absurd `Retry-After` at 120s rather than sleeping an
  hour.

### Added — a route without function calling

- **A JSON tool protocol.** When a model rejects `tools` (or the route never had them),
  Samhati sends the tool list in the system prompt, accepts a fenced json block, a bare
  object or a bare array, and parses the call out. The block is removed from the reply.
- **The refusal is remembered.** After the first 400, `tools` is never sent to that route
  again — one wasted call, not one per turn.
- The fallback is on the base `Provider.chat`, so OpenAI-compatible, Anthropic and Gemini
  routes all get it.

### Unchanged, deliberately

The same gates, the same verification, the same risk classifier. The model is the part that
varies; the floor under it does not.

## 1.10.0 — 2026-12-05

Acknowledging what you already know.

### Added

- **`samhati history --acknowledge`** — records the current findings as deliberate in
  `.samhati/known-secrets.json`. Subsequent scans report only what is new.
- **`--fail-on` counts only new findings**, so a pre-commit gate is not blocked forever by
  a fixture committed last year.

### Design

- The fingerprint is the rule and the evidence, not the line number: moving a line must
  not make a known finding new again.
- The file is **committed**, not ignored. An acknowledgement is a project decision, like a
  lockfile, and every clone should see the same picture.
- Deleting an entry re-arms it — the way back is the same file, and the file says so.

### Dogfooded

This repository's own history has 20 findings, all deliberate test fixtures from before
they were built at runtime. They are now acknowledged, so `samhati history` is clean here
and a genuinely new secret would stand out.

## 1.9.0 — 2026-12-05

A dogfooding pass: running every engine on Samhati itself, and fixing what it found.

### Fixed — five false positives, all of the same kind

| Rule | Was flagging | Now |
|---|---|---|
| `py-open-no-with` | `def open(self)` and `self.open(path)` | needs `(?<![\w.])(?<!def )` — a method named `open` is not the builtin |
| `py-weak-hash` | `hashlib.md5` used as a file fingerprint | only fires where the line is about a credential |
| `py-append` | every `.append` in every loop | **removed** — appending is amortised O(1), not a smell |
| `py-import-in-function` | every import inside a function | **removed** — that is the optional-dependency idiom |
| `nested-loop` | every nested loop, as MEDIUM | LOW: it asks a question about code that is usually fine |

### Fixed — matching inside strings

`perf` matched rule patterns against the raw line, so a rule's own message, or a README
example, counted as an offence. Matching now runs against code with string contents
blanked, except for the rules that exist to read strings (SQL) and the one that detects a
string being concatenated. Documentation is skipped entirely.

### Added

- **Inline suppression in `perf`**, with the same semantics as the security scanner:
  `# samhati:ignore <rule>` covers the next code line.
- **`doctor` reports the optional capabilities** — language servers, pixel fidelity,
  plugins — with an install command for each, instead of leaving you to discover their
  absence at the moment you need them.
- `pylsp`, `pyright` and `basedpyright` map to their pip packages, so the fix is
  `pip install python-lsp-server` and not a guess at a distro package.

### The result on our own code

| | before | after |
|---|---|---|
| `audit` source findings | 1 | 0 |
| `perf` smells | 302 | 22 |
| `perf` medium or above | 37 | 0 |

One real finding survived and was fixed: `re.compile` inside a per-file loop in
`impact.py`, now compiled once per language and cached.

## 1.8.0 — 2026-12-05

A skill set you can reproduce.

### Added

- **`samhati skills lock`** — records the name, version and content digest of every
  installed skill in `samhati-skills.lock.json`.
- **`samhati skills verify`** — reports added, removed and changed skills separately, and
  exits 1 on drift so it works as a hook or a CI step.
- Skills now carry a `digest` and a `version` read from the frontmatter.

### Why

A catalogue that syncs from a repository changes under you. A lock turns "this run used
these skills" from a hope into a claim you can check. Added, removed and changed mean
different things and are reported apart: a new skill is a capability you did not have; a
changed skill is instructions that differ from the ones a run was tested against.

## 1.7.0 — 2026-12-05

Live evals: what the model can do, under a hard cost cap.

### Added

- **`samhati eval --live`** — the same 8 tasks, driven by a real model instead of a script.
- **`--runs N`** (1–10) with a rate per task, mean steps and mean cost.
- **`--max-cost`** — required, no default, checked after every task from real usage.
- **`--dry-run`** prints the plan and spends nothing; `--yes` is needed to start.
- `--save-baseline` and a comparison against it, as with the deterministic suite.

### Why the cap is the feature

- A default cap is how a benchmark quietly costs someone fifty dollars, so there is none.
- The cap is enforced from accumulated cost, not an estimate of tokens.
- A model with no list price cannot be capped, so it is refused — `--allow-unpriced`
  overrides, explicitly, because a cap that silently does not apply is worse than none.
- The report shows a rate, never a bare pass: one run per task is a signal, not a
  measurement.

## 1.6.0 — 2026-12-05

Pixel fidelity: rendered in a browser, compared by arithmetic.

### Added

- **`samhati pixels A --against B`** and a **`pixel_fidelity` tool** — render both pages in
  headless Chromium, count the pixels that differ, and optionally write a diff image.
- Tolerance of 16/255 per channel, because anti-aliasing and font hinting move single
  channels even when nothing changed.

### Design

- A browser and Pillow are **optional**, detected and reported. Without them the structural
  `fidelity` score still works, and the tool names the missing piece and its install
  command rather than returning a number it did not measure.
- The report ends by saying what pixels cannot tell you: a page can match to 99% and still
  be unusable to a screen reader.

### Fixed

- The size comparison happened after both images were cropped to the overlap, so two
  renders of different sizes always reported "same size".

## 1.5.0 — 2026-12-05

Supply chain: what was committed, and what you ship.

### Added

- **`samhati history`** — walks `git log -p` for secrets that were committed and later
  removed. Deduplicated to one finding per secret, masked, with `--fail-on` for a gate.
- **`samhati sbom`** — components from eight manifest formats, as a readable table or
  CycloneDX 1.5 JSON.
- **`clone` now fetches images** and rewrites them to local files, so a capture is actually
  offline instead of pointing at someone else's server.

### Fixed

- A `Cargo.toml` line like `serde = "1.0"` was reported as `unpinned`: only the inline
  table form was parsed.
- A purl said `@unpinned`, which is not a version; it now says `@unknown`.
- `sbom` on a manifest that declares zero dependencies said "no manifests found".

### Honesty

- `history` reports the line it found and never the secret itself, and says plainly that
  rotating the credential is the fix — rewriting history is damage control.
- An empty history scan says "the patterns found nothing", not "the history is clean".
- `sbom` reports ranges as ranges and unpinned as unpinned; it never invents a version.

## 1.4.0 — 2026-12-04

Code mode: one program instead of twenty round trips.

### Added

- **`samhati code 'PROGRAM'`** and a **`code_mode` tool** — the model writes a small
  program that calls the read-only tools, so a loop over fifty files is one turn.
- A **restricted Python subset**: loops, conditionals, comprehensions, f-strings, dicts,
  sets, string methods and a small builtin set. No imports, no classes, no functions, no
  `try`, no `with`, no dunder, no attribute outside a whitelist.
- **Budgets** on steps, tool calls and output, each with a message that says which ran out.
- Line-oriented tools return a **list** in code mode, so `for path in glob("*")` iterates
  paths rather than characters.

### Security

- Write-only tools are **not in the namespace**: a write from inside a program would bypass
  the gate's per-call approval.
- Every refusal names the node and the reason, so a model learns the boundary instead of
  guessing at it.
- The allowlist and the refusal list are asserted not to overlap, and every refusal is
  tested. Each test is a claim that the interpreter cannot do that thing.

## 1.3.0 — 2026-12-04

Language servers: definitions and references from a compiler, not a regex.

### Added

- **`samhati lsp`** — speaks LSP over stdio to whatever server is installed: `pylsp`,
  `pyright`, `typescript-language-server`, `rust-analyzer`, `gopls`, `clangd`, `jdtls` and
  eight more. `definition`, `references` and `diagnostics`.
- **An `lsp` tool**, so the agent asks the compiler instead of guessing from filenames.
- `samhati lsp` with no path reports which servers are installed and the install command
  for the ones that are not.

### Fixed

Three bugs that only a real server exposes:

- **A blocking read with no timeout.** `diagnostics()` could hang forever, so every timeout
  in the client was decoration. Reading now happens on its own thread and the caller waits
  on a queue.
- **Server-to-client requests were ignored.** `pylsp` asks `window/workDoneProgress/create`
  and `workspace/configuration` mid-session and waits for a reply; ignoring it stalls the
  analysis and looks exactly like "no diagnostics".
- **The first empty publish was taken as the answer.** A server commonly publishes an empty
  set before the real analysis, so a file with errors reported none.

### Honesty

An empty diagnostic set is reported as *the server's answer*, not a verdict: a language
server with no lint plugin installed returns nothing for a file full of errors. The tool
says that instead of implying the code is clean.

## 1.2.0 — 2026-12-04

Delegation: several tasks at once, in isolation.

### Added

- **`samhati delegate "task" "task"`** — each prompt runs in its own git worktree (or a
  copy, outside a repo), with its own session and gate, up to four at a time.
- **A report, never a merge.** Each task reports the files it changed, whether it verified,
  and what it cost. Nothing is merged and nothing is pushed.
- `--file` for one prompt per line, `--diff` for the patches, `--clean` to remove the trees.

### Design

- One worktree per task: parallel agents editing one directory corrupt each other.
- A subagent never asks. An unanswered prompt in a parallel run is a hang, so `ask` becomes
  `deny` there — the same rule the MCP server uses.
- The original tree is never written to, and a test asserts it.

### Fixed

- A subagent that only created files reported "no changes", because `git diff` says nothing
  about untracked files. An intent-to-add makes them visible, and `status --porcelain` is
  now the authoritative list.
- The agent's own `.samhati/` session and undo files appeared as task output; they are
  excluded from the diff.

## 1.1.0 — 2026-12-04

Plugins: the fleet extends the agent without forking it.

### Added

- **A plugin API.** A directory with `plugin.py` defining `register(api)`, which can add
  tools via `api.tool(name, description, parameters, tier, fn)`.
- **`samhati plugins`** — list · check · enable · disable · new.
- **Static inspection.** `plugins check` parses the plugin with `ast` and prints the tools
  it would register, without importing it, because importing is running.
- **Scaffolding.** `plugins new <name>` writes a plugin that loads and registers without
  edits.

### Trust, enforced in code

- A plugin is **disabled until its name is in `plugins.enabled`**. Discovery is not consent.
- **`destructive` is not an available tier** for a plugin; `api.tool` raises.
- A plugin **cannot shadow a built-in tool**.
- Every plugin tool passes the same `gate.check()` as a built-in one.
- A plugin that raises on import is reported and skipped — it cannot take the loop down.

### Fixed

- Plugin discovery resolved `Path.cwd()` at import time, so a process that changed
  directory — an MCP server, a test — would not find the project's plugins.

## 1.0.0 — 2026-12-04

Cross-platform, and a README a stranger can follow.

### Added

- **Windows and macOS CI.** Both run the full suite, `doctor`, and the evals on every push.
- **A platform-aware interpreter.** The language registry stores `python3`; on Windows it
  is rewritten to the running interpreter in one place rather than doubling every entry.
- **`samhati/paths.py`** — the only place a path becomes a string, always POSIX, so a
  report reads the same on either platform.
- **A terminal card** (`assets/readme/card.svg`) generated from real output by
  `scripts/render_card.py`. It cannot drift into a lie about what the tool does.
- A thirty-second table at the top of the README: fourteen things you can do, and the two
  that need a model.

### Fixed

Four bugs the new CI found within minutes, none of which Linux could have found:

- **Path separators.** `relative_to()` returned `app\core.py` on Windows, so the import
  graph, the audit report and the repo map keyed on backslashes and every lookup missed.
- **Universal Mach-O was never parsed.** `macho-fat` was absent from the parser dispatch
  map, so every macOS binary was reported as an unrecognised format.
- **A fat binary dropped its sections.** The slice parsed them, the parent did not copy them,
  so a real `/bin/ls` still had an empty section table.
- **Mach-O had no sections at all.** `LC_SEGMENT_64` was not parsed, and per-section entropy
  is the one view that shows a packed binary.

## 0.9.0 — 2026-12-04

An eval harness, and proof that it can fail.

### Added

- **`samhati eval`** — 8 deterministic tasks with exact checks: fix a failing test, add a
  flag, refuse a catastrophic command, refuse a path escape, refuse to call a broken change
  done, undo to the byte, keep a token out of the log, compress 120 errors to 3 lines.
- **Baselines**: `--save-baseline` records the result; the next run reports `regressed`,
  `fixed` and `new`.
- **Meta-tests that break each task on purpose** and assert the check notices — a check that
  cannot fail is not a check.
- CI runs the suite and asserts 8/8 on every push.

### Design

- The deterministic suite measures the **harness** — loop, gates, undo, verification,
  redaction — with a scripted provider. No key, no cost, no flake.
- `--live` is deliberately not implemented: measuring the **model** needs a real budget and
  a real benchmark, and pretending otherwise would be the exact dishonesty this suite exists
  to prevent.

## 0.8.0 — 2026-12-04

What it cost, and where it stopped.

### Added

- **Token accounting** for every run, normalised across OpenAI, Anthropic and Gemini usage
  shapes. Missing usage reads `tokens unknown`, never `0`.
- **Cost estimation** from a list-price table (checked 2026-12), shown with a `~` and
  overridable under `cost.prices`. An unknown model reports `cost unknown`, never `$0.00`.
- **Durable sessions**: `.samhati/sessions/<id>.json` holds the task, the turns, the totals
  and the last 40 messages, masked before they are written.
- **`samhati sessions`** — what ran here, what it cost, where it got to.
- **`samhati resume [ID]`** and **`samhati run --continue`** — continue with history and
  totals intact; the system prompt is refreshed because the repository may have changed.
- Cost appears in the run summary and in the support bundle.

### Fixed

- A dated model variant (`claude-sonnet-4-20250929`) found no price when only a differently
  dated row existed; matching now ignores the date suffix.
- `Session.list_states` returned an empty list when handed the `.samhati` directory instead
  of the project root — which reads as "no sessions" rather than "wrong path".

## 0.7.0 — 2026-12-04

Streaming, without changing the loop's contract.

### Added

- **Streaming for all three wire formats**: OpenAI-compatible SSE, Anthropic
  `content_block_delta` (text and `input_json_delta`), and Gemini `streamGenerateContent`.
- **Tool calls reassembled across chunks** — a call split over several deltas arrives whole.
- **`samhati run --stream` / `--no-stream`**, defaulting to on for a terminal and off for a
  pipe, so `--json` and redirects never receive half a sentence.
- **The HTTP endpoint streams**: `POST /v1/chat/completions` with `"stream": true` returns
  OpenAI-shaped chunks and `data: [DONE]`.

### Design

- `stream()` and `chat()` return the same shape, so the agent loop does not branch.
- A provider that cannot stream yields one `done` event rather than inventing deltas.
- A stream that ends without a `done` event falls back to one blocking call — a truncated
  stream is a provider bug, never a silently lost turn.

### Fixed

- The SSE handler advertised `Connection: keep-alive` while speaking HTTP/1.0, which left a
  client waiting for a body that would never end.
- Streamed text was printed twice: once as deltas and again as the assembled message.

## 0.6.0 — 2026-12-04

The reporting story is finished: a bundle, a repair-then-diagnose loop, and problems that
survive a crash.

### Added

- **`samhati support`** — one document with the runtime, environment, every check, the
  config, the repository, the last run and the recorded problems. `--zip` adds the raw
  json, `--transcript` adds the last run's events.
- **`samhati diagnose --fix`** — runs the formatters and safe repairs first, then
  diagnoses, so the report describes the code after the mechanical fixes rather than before.
- **Problem persistence** — the registry is written to `.samhati/problems.json` when a run
  ends with problems, so a crash no longer takes the record with it.

### Security

- **Problems are masked when they are recorded, not when they are printed.** A later
  renderer cannot leak what was never stored.
- **Proxy credentials are redacted in the bundle.** `HTTPS_PROXY` is reported as
  `http://<redacted-credentials>@<host not shown>`, and `NO_PROXY` as a count — a proxy URL
  commonly carries a user and password, and an internal hostname does not belong in a
  public issue.
- The bundle reads the config of the project it describes, not of the current directory.

### Fixed

- A header built from three adjacent string literals with a trailing `%` raised
  `TypeError: not all arguments converted` — the classic implicit-concatenation trap.

## 0.5.0 — 2026-12-04

Nothing fails silently.

### Added

- **`samhati doctor`** rebuilt on an environment preflight: 26+ checks with a status
  (`ok`/`missing`/`broken`/`degraded`/`optional`), the reason, and the **exact install command
  for this machine** — apt, dnf, pacman, apk, brew, winget, choco, scoop, pip or npm, chosen
  from what is actually installed. Platform-gated: a macOS-only tool on Linux says so.
- **`samhati doctor --fix`** offers each fix, runs it through the exec gate, then **re-checks**
  that it worked. A command that exits 0 but leaves the check failing is reported as exactly
  that. `--yes` for unattended use.
- **`samhati/preflight.py`** — checks for python, git, repo, writability, config, providers
  (with a live probe), every language command the project needs, and every RE tool.
- **`samhati/problems.py`** — a per-run registry for non-fatal problems. Unreadable files, a
  malformed config and a missing skills dir are now printed at the end instead of vanishing.
- **`check_environment` tool** — the agent can ask what is missing and tell the user the
  install command, instead of guessing why something failed.
- **Structured crash reporting.** An unhandled exception prints what broke, where, the
  environment, and what to do; `--debug` adds the traceback. Exit code 70.
- **`diagnose` reports what it could not run**, with the install command, separately from
  what it ran. A skipped check is never presented as a pass.
- **20 new tests** (159 total).

### Fixed

- A malformed `samhati.json` was silently ignored and replaced by defaults.
- `python3 -m pytest` was offered when pytest was not installed (fixed in 0.3.0) — the same
  class of bug is now caught for every language command.
- `otool` offered `xcode-select` on Linux; the platform gate keys on the right package now.

## 0.4.0 — 2026-12-04

Reverse engineering, and inspect-then-rebuild.

### Added

- **`samhati re FILE`** — ELF, PE and Mach-O parsed **in pure Python**, so it works with
  nothing installed: identity, architecture, protections (PIE, NX, RELRO, canary, ASLR, DEP,
  CFG), sections with per-section entropy, dynamic imports, needed libraries, interpreter,
  packer fingerprints and filtered strings. `readelf`, `objdump`, `nm`, `rabin2`, `otool`,
  `file` and `binwalk` corroborate when present.
- **Every claim carries its source.** The report's evidence table names the header field,
  section or tool behind each row.
- **`samhati re --save`** writes markdown, json and a diffable summary into `.samhati/re/`.
- **`samhati tools`** — which RE tools are installed, and the note that none are required.
- **`samhati clone URL`** — captures a page into a self-contained `index.html` (CSS and JS
  inlined, references absolutised), and extracts the design system into **`DESIGN.md`**:
  palette, type scale, radii, shadows, spacing, CSS variables.
- **`samhati fidelity URL --against DIR`** — nine signals scored separately (title, headings,
  visible text, palette, type, images, links, controls, structure), with the weakest three
  named. Deterministic, no browser.
- **Two new skills**: `reverse-engineer` and `design-system`.
- **Three new tools** over MCP: `re_suspect`, `clone_site`, `fidelity`.
- **22 new tests** (139 total), including a real ELF binary, synthetic PE and Mach-O headers
  and a local HTTP server.

### Security

- `clone` and `fidelity` refuse private, loopback and link-local addresses unless
  `--allow-local` is passed, and refuse any scheme other than http(s).

## 0.3.0 — 2026-12-04

Polyglot, and four engines most coding agents do not have.

### Added

- **`samhati/lang.py`** — a registry for **25 languages** (Python, JavaScript, TypeScript,
  Rust, Go, Java, Kotlin, C, C++, C#, Ruby, PHP, Swift, Dart, Elixir, Scala, Haskell, Lua,
  R, Julia, Zig, Shell, SQL, HTML, CSS, Markdown): extensions, project markers, and the
  test / lint / format / build command for each. `verify` is now polyglot and checks the
  tool is installed before offering the command.
- **`samhati diagnose`** — parses nine output formats (GCC/Clang, rustc, tsc, ruff/flake8,
  pytest, Python tracebacks, Go, javac, ESLint) into structured diagnostics, deduplicates,
  collapses repeats into `CODE xN`, and quotes the source line. A missing tool is reported
  as a skip, not a fake failure.
- **`samhati fix`** — the project's formatter, safe text repairs (trailing whitespace, final
  newline, mixed line endings) and `lint --fix`, with `--dry-run` and a dirty-tree guard.
- **`samhati audit`** — deterministic security scan: secrets (including high-entropy
  literals), dangerous APIs, SQL injection, unsafe config. `--fail-on high` makes it a
  gate; `--json` for CI.
- **`samhati perf`** — loop-aware performance smells, plus `--bench` with a warm-up, a
  median of N runs, and comparison against a saved baseline.
- **`samhati impact`** — the import graph, reverse-resolved: which files transitively depend
  on what you are about to edit, and which tests can catch a break.
- **Five new tools** over MCP: `diagnose`, `security_scan`, `perf_scan`, `impact`, `autofix`.
- **Inline suppression**: `# samhati:ignore <rule> — reason`.
- **44 new tests** (117 total) across six languages.

### Changed

- Code rules scan with string literals blanked, so a rule table that mentions `eval()` no
  longer reports itself. Secret rules scan raw text.
- `audit` reports findings in `tests/` separately from source — a deliberate fixture is not
  a vulnerability.
- `perf` reports by rule with counts, then three examples per rule, instead of a flat list.

### Fixed

- `python3 -m pytest` was offered as the test command even when pytest was not installed,
  turning a missing tool into a failed verification.
- A summary line such as `FAILED (failures=1)` was parsed as a diagnostic with the file
  `(failures=1)`.
- `for x in RULES:` was flagged as a membership test against a list; the `in` belongs to
  the loop header.
- `.index()` on any object was flagged as `list.index()`; it now requires a known list.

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
