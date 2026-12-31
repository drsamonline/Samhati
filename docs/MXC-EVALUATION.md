# microsoft/mxc — evaluated for the Windows `exec` sandbox

**Status:** evaluated 2026-12-31, not adopted. **Decides:** P2-10. **Input:** `docs/EXEC-TIER.md`
§4 (the Windows row) and §5 (the acceptance probes).

`EXEC-TIER.md` put mxc forward as the only option covering model-authored code on Windows and asked for
it to be evaluated against the probes before a jail is written by hand. This is that evaluation.

## What mxc is

A sandboxed code-execution system for untrusted code — model output, plugins, tools — on Windows, Linux
and macOS, with several containment backends behind one schema. The backend is chosen by the
`containment` field of a JSON request: an abstract intent (`process`, `vm`, `microvm`) resolves per host,
or a concrete backend is named (`processcontainer`, `windows_sandbox`, `isolation_session`, `bubblewrap`,
`lxc`, `hyperlight`).

| Platform | Default backend | Others | Notes |
|---|---|---|---|
| Windows 11 x64 / ARM64 | `processcontainer` | `windows_sandbox`, `wslc`, `microvm`, `hyperlight`, `isolation_session` | the last four are experimental |
| Linux x64 / ARM64 | `bubblewrap` | `lxc`, `hyperlight` | |
| macOS | seatbelt | | |

Source: the repository README and `docs/schema.md` —
https://github.com/microsoft/mxc and https://github.com/microsoft/mxc/blob/main/docs/schema.md

## The two Windows backends, as documented

**`processcontainer`** — process-level isolation through native PSEC (BaseContainer). The schema says a
request the host cannot fully enforce is rejected before the container is created, and that neither a
newer schema version nor `--experimental` turns on an AppContainer fallback.

**`windows_sandbox`** — VM isolation, experimental, needs `--experimental`. Two modes: create-and-run
(one fresh disposable VM per invocation, torn down after) and container lifecycle operations
(`provision`, `start`, `exec`, `stop`, `deprovision`) behind a detached host daemon. Its documented
limits:

- one Windows Sandbox VM per logon session;
- create-and-run pays the full VM boot cost on every invocation;
- network is **block-only** — allow-lists, block-lists, proxies and unrestricted egress are rejected;
- filesystem sharing is directories only, absolute paths, no files;
- create-and-run stdin is capped at 64 MiB;
- container lifecycle operations have no idle timeout.

Source: https://github.com/microsoft/mxc/blob/main/docs/backends/windows-sandbox/windows-sandbox.md

The maintainers' own answer to an issue about that backend's networking, 2026-10-24: the Windows Sandbox
backend "is still experimental, and we've postponed further work on it for now" — the focus is the
backends shipping non-experimental. Source: https://github.com/microsoft/mxc/issues/793

## Against the nine probes

| Probe | mxc | Reading |
|---|---|---|
| P1 write outside | mapped roots only: `filesystem.readwritePaths`, `readonlyPaths`, `deniedPaths`; files and nested roots are rejected | **would pass** — the boundary is a mapped directory, not a path filter |
| P2 write in scope | same, in the other direction | **would pass** |
| P3 home unreadable | nothing is mapped unless it is named; `%USERPROFILE%` is not mapped by default | **would pass** |
| P4 network denied | block-only on `windows_sandbox`; `processcontainer` documents network policy | **would pass** — but an allow-list (`network: ["pypi.org"]`, the policy `EXEC-TIER` §6 wants) is **rejected** on `windows_sandbox` |
| P5 fork cap | not stated in either backend's document | **unknown** — needs a run |
| P6 memory cap | not stated in either backend's document | **unknown** — needs a run |
| P7 timeout | `process.timeout` in the request JSON (60000 ms in the sample) | **would pass** |
| P8 no escape by `exec` | the guest runs `cmd.exe /C` inside the boundary | **unknown** — needs a run |
| P9 attribution | the backend is named in the request and in the result | **would pass** |

Four probes are answered by the documentation, one is answered the wrong way for the policy this
project wants, and three need a machine to run them on.

## Why it is not adopted now

1. **The Windows backend that does the containing is experimental, and its maintainers have postponed
   it.** `windows_sandbox` is the one that isolates the workload; `processcontainer` is the default and
   is not experimental, but the documentation does not say what it does with memory and process caps.
2. **It is a native binary, not a Python library.** `wxc-exec.exe` is called with a JSON request. Samhati
   is Python 3.9+ with no runtime dependency; a containment tier that only exists when a second binary
   is installed is the `result.sandbox == "none"` case with extra steps — and `EXEC-TIER` §3 already says
   that case must be visible rather than decorative.
3. **The network policy is coarser than the contract.** `EXEC-TIER` §6 gives a repository
   `"exec": {"network": ["pypi.org"]}`. `windows_sandbox` accepts no allow-list at all.
4. **It wants Windows 11** for the default backend; the fleet's Windows machines were not checked for
   `winver` in this evaluation.

## What would change the answer

- `windows_sandbox` leaving experimental — re-read its document, then run the three unknown probes.
- A `processcontainer` document that states the memory and process caps — the P5 and P6 answers are the
  two that decide whether a backend is a sandbox or a wrapper.
- A probe run on a Windows 11 machine: `wxc-exec.exe` with the P1, P5, P6 and P8 commands from
  `EXEC-TIER.md` §5. Nothing here was run — this machine is Linux and has no Windows Sandbox feature.

## The decision

**AppContainer + Job object stays the first Windows backend**, as `EXEC-TIER.md` §4 recommends. mxc is
recorded as the candidate for a second look, with the three probes named above as the test it has to
pass, rather than as a dependency to take on now.
