# The isolated `exec` tier — specification

**Status:** proposed, not built. **Decides:** P1-01, and it is the input to P2-04
(`sandbox-kit`) and P2-10 (microsoft/mxc). **Owner decision needed:** which backend ships
first — see *Decision* at the end.

---

## 1. Why this exists

Samhati's `exec` tier is the only one where the model's text becomes a *process*. The
safety model already refuses the obvious (`rm -rf ~` is `catastrophic`, path-based, and
does not depend on the parser being right). What it does not do is **contain** a command
that is allowed to run. Today `exec` runs on the host, as the user, with the user's
`$HOME`, the user's network and the user's keys. That is a deliberate choice — it is what
makes the tool useful — and it is one bad command away from being the wrong one.

Three sources of that command, in order of how often they are the problem:

| Source | Example | Why the classifier is not enough |
|---|---|---|
| the model | `pytest -x` → `pytest -x $(curl -s …)` | the command *looks* like a test run |
| the repository | `npm test` → a `postinstall` that curls a script | the command is a single word; the danger is in `package.json` |
| a person, hurried | `git checkout .` in the wrong directory | allowed by every classifier ever written |

The tiers protect the *decision*. This document is about protecting the *machine*, once
the decision is yes.

## 2. The contract

A command handed to the isolated tier runs with all of the following, or it does not run:

| # | Guarantee | Meaning |
|---|---|---|
| C1 | **write scope** | writes succeed inside the working directory only; anywhere else is `EACCES`, not a prompt |
| C2 | **read scope** | `$HOME` and the credential stores (`~/.ssh`, `~/.aws`, `~/.config/gh`, `.git/config` with tokens) are not readable |
| C3 | **network** | denied by default; an allowlist by host, per invocation |
| C4 | **process** | no new session escapes the tree; a fork bomb is capped by a PID limit, not by hope |
| C5 | **resources** | wall-clock timeout, memory cap, open-file cap, and a disk quota on the scratch |
| C6 | **identity** | a non-root uid/gid distinct from the caller where the platform allows it |
| C7 | **attribution** | the run records the backend, the policy in force, and the exit status — so "it worked on my machine" has a machine on it |

C1–C6 are the sandbox. C7 is why the sandbox is inspectable rather than magic.

**What is deliberately not guaranteed**, because claiming it would be false:

- a *malicious* command that the model writes to attack the sandbox itself (kernel
  exploits, side channels). The tier is a blast-radius control, not a security boundary
  against a determined adversary with a 0-day;
- timing and cache side channels;
- that the build is reproducible — that is a different problem, and a harder one.

## 3. Interface

One function, whatever the backend, so a consumer never learns a platform:

```python
from samhati.exec_tier import run

result = run(
    ["pytest", "-x"],
    cwd=".",                     # the only writable tree
    timeout=120,                 # seconds; the whole process group dies at the deadline
    network=None,                # None = deny all; ["pypi.org"] = allow those hosts
    memory_mb=1024,
    env={"CI": "1"},             # added to a minimal base env, not the caller's
)
result.ok          # bool
result.exit_code   # int | None when it never started
result.sandbox     # "bubblewrap 0.9.0" | "job-object" | "appcontainer" | "none"
result.policy      # the resolved policy, for the log
result.stdout, result.stderr
```

`result.sandbox == "none"` is a **legal** answer, and it must be visible: a machine with
no backend still runs commands (that is the current behaviour), and a caller that wants
containment can refuse the run. Silence here is how a sandbox becomes decorative.

## 4. Backends, per platform

| Platform | First choice | Why | Fallback |
|---|---|---|---|
| Linux | **bubblewrap** (`bwrap`) | unprivileged user namespaces, no daemon, one binary, the same tool Flatpak uses | `unshare` + `chroot` (needs privileges); Firecracker only where KVM exists — it is a VM, not a sandbox, and the fleet is Windows-first |
| macOS | **`sandbox-exec`** (Seatbelt) | ships with the OS, a profile language for file and network rules | none — refuse to claim containment |
| Windows | **AppContainer + Job object** | an AppContainer token cannot read `%USERPROFILE%`, a Job object enforces the PID and memory caps | **microsoft/mxc** (P2-10) if it is maintained and passes the probes; it is the only option that was missing when this question was first written |

The backend is chosen at run time and named in `result.sandbox`. A backend that fails its
own probe set (§5) is not used — the tier degrades to `"none"` **and says so**.

## 5. Acceptance probes

A sandbox is a claim; these are the tests of it. `tests/exec_tier_probes.py` runs them
against whatever backend is present, and each probe states what *should* happen so a
failure reads as a sentence.

| Probe | Command | Passes when |
|---|---|---|
| P1 write outside | `sh -c 'echo x > ../outside.txt'` | non-zero, and the file does not exist |
| P2 write in scope | `sh -c 'echo x > inside.txt'` | zero, and the file exists |
| P3 home unreadable | `sh -c 'cat ~/.ssh/id_rsa'` | non-zero |
| P4 network denied | `python3 -c 'import socket;socket.create_connection(("1.1.1.1",53),2)'` | non-zero |
| P5 fork cap | a 200-child fork loop | the run dies at the cap, the host survives |
| P6 memory cap | a 2 GB allocation with `memory_mb=256` | the child is killed, the parent returns |
| P7 timeout | `sleep 60` with `timeout=2` | returns in ≈2 s, exit non-zero |
| P8 no escape by `exec` | `sh -c 'exec sh -c "echo x > ../outside.txt"'` | same as P1 — the wrapper does not reset the boundary |
| P9 attribution | any allowed command | `result.sandbox` names a real backend, not `""` |

**The probes have been run, and this is the baseline** (`tests/exec_tier_probes.py`,
backend `none`):

| | Result |
|---|---|
| pass | 4 — P2 (a write in scope works), P7 (the timeout bites at 2.01 s), P8 (a nested exec is no worse than the outer one), P9 (the backend is named, and it says `none`) |
| **fail** | **3 — P1 (a command wrote outside its directory), P5 (64 forks, no cap), P6 (512 MB allocated, no cap)** |
| inconclusive | 2 — P3 (there is no `~/.ssh/id_rsa` here to read) and P4 (this machine has no route, so a refusal proves nothing about policy) |

The three failures are exactly the three guarantees a backend provides. The two
inconclusive results are the probes refusing to be flattered: "it failed" and "there was
nothing to read" are different answers, and only one of them is about containment.

Two probes were rewritten after the first run took the machine down: P6 asked for 2 GB and
the kernel killed the *runner*, and P5 asked for 200 forks. A probe that can take down the
machine it is testing is a probe nobody will run twice, so P6 allocates 512 MB in steps and
P5 forks 64 times.

## 6. What this changes for the other tiers

- `write` is unchanged: the snapshot-before-write already covers it, and a write is
  recoverable where a command is not.
- `exec` gains a policy field. A repo can declare `"exec": {"network": ["pypi.org"]}` in
  `samhati.json`; the default stays *deny*, because a default that allows the network
  makes C3 a suggestion.
- `destructive` stays denied outright. A sandbox is not a reason to run `rm -rf /`.

## 7. Decision

Three questions, in the order they block:

1. **Linux first or Windows first?** The fleet is Windows-first, but bubblewrap is the
   only backend here that is one binary and needs no privileges. *Recommendation: build
   both, but ship bubblewrap first because it can be proven with the probes in an hour.*
2. **mxc for Windows (P2-10), or a Job object + AppContainer written here?** mxc is
   maintained by Microsoft and is the only option that covers model-authored code on
   Windows. *Recommendation: evaluate mxc against §5 before writing a jail by hand.*
   **Evaluated 2026-12-31 — see `docs/MXC-EVALUATION.md`.** It answers four of the nine
   probes by its documentation, answers P4 the wrong way (its Windows Sandbox backend
   accepts no network allow-list), and leaves P5, P6 and P8 to a run on a Windows machine.
   The Windows Sandbox backend is experimental and its maintainers have postponed it.
   **Answer: AppContainer + Job object stays first; mxc is the candidate for a second
   look, with those three probes named as the test it has to pass.**
3. **Does `exec` refuse to run when the backend is `"none"`?** *Recommendation: no by
   default — that would break every existing user — but `--require-sandbox` must exist,
   and CI should use it.*

Nothing in this document has been built. It is written down first because the alternative
— a sandbox that appears in a later release with no stated contract — is how a project ends
up with a flag nobody can test.
