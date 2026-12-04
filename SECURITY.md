# Security

## Reporting

Open a private security advisory on this repository, or email the maintainer. Please do not
open a public issue for anything that could let a model destroy data.

## The threat model, stated honestly

Samhati runs an LLM's proposed actions on your machine. The model is untrusted input.

**What is defended:**

- **Destructive shell commands.** A deterministic classifier scores every `exec` by blast
  radius before it runs. `catastrophic` (home, root, credential stores, block devices) is
  refused at every permission setting, including `--yes`, including `exec: allow`.
- **Path escapes.** Every tool resolves its path and refuses anything outside the project
  root unless explicitly constructed with `allow_outside=True`.
- **Silent data loss.** Every mutation is snapshotted to `.samhati/undo/<session>/` before
  it happens. `samhati undo` reverses it.
- **Self-granted permission.** A non-interactive run has no prompter, so any tier set to
  `ask` is denied rather than auto-approved. `--yes` cannot approve `destructive`.
- **Credential leakage into a run.** Keys are read from the environment by name and are
  never written to a config, a log or a tool argument.

**What is NOT defended:**

- **A static parser is not a sandbox.** `sh -c "$(printf '\x72\x6d') -rf ~"` defeats any
  classifier. This is why `confirm` is a question and `catastrophic` is a short, absolute,
  path-based list rather than a clever parse.
- **Prompt injection from repository content.** A malicious README or comment can try to
  steer the model. The gates limit what a successful injection can achieve, but they do not
  prevent the attempt.
- **Network egress** from an allowed command. `exec: allow` plus a `low`-risk command is
  enough to reach the internet.
- **Resource exhaustion.** A step budget bounds the loop; it does not bound a single
  command's CPU or memory.

**Recommended posture:** run Samhati as an unprivileged user, keep `exec` on `ask` unless
you are in a disposable checkout, keep `destructive` on `deny`, and read `samhati runs`
after anything that touched a lot of files.
