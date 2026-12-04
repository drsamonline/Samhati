"""Deterministic risk classification for shell commands.

Stage 1 of a two-stage cascade: a cheap, high-recall, no-network filter that runs
on every command. Stage 2 (the confirmation gate) only runs when this returns
anything other than SAFE.

Design, and the reasoning behind it, follows jcode's `command-risk` crate (MIT,
github.com/1jehuang/jcode): classify by *blast radius*, not by command name,
because a denylist of `rm -rf` misses `find -delete`, `shred`, `truncate`, `dd`
and `> file`. Bias hard toward recall: a false positive costs one confirmation
turn, a false negative costs a home directory.

This is defence in depth, not a sandbox. A determined `sh -c "$(printf ...)"`
defeats any static parser, which is exactly why CONFIRM is a question and why
CATASTROPHIC is a small, absolute, path-based deny that does not depend on
parsing the command correctly.
"""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import List, Optional, Sequence

SAFE = "safe"
LOW = "low"
CONFIRM = "confirm"
CATASTROPHIC = "catastrophic"

ORDER = {SAFE: 0, LOW: 1, CONFIRM: 2, CATASTROPHIC: 3}

# Absolute, path-based deny. These never run, whatever the model says.
_PROTECTED_ROOTS = [
    "/", "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/opt", "/proc",
    "/sbin", "/srv", "/sys", "/usr", "/var",
]
_HOME_SUBDIRS = [
    ".ssh", ".gnupg", ".aws", ".config", ".git-credentials", ".netrc",
    ".kube", ".docker", ".password-store", ".samhati",
]

_DESTRUCTIVE_CMDS = {
    "rm", "rmdir", "shred", "truncate", "dd", "mkfs", "fdisk", "parted",
    "wipefs", "chmod", "chown", "mv", "cp", "install", "ln", "unlink",
    "tee", "sed",
}
# Interpreters are only destructive when handed code inline. `python3 -m pytest`
# is the most common command in a coding session and must not be flagged.
_INTERPRETERS = {"python", "python3", "node", "ruby", "php", "perl", "deno", "bun"}
_HARD_DESTRUCTIVE = {"shred", "truncate", "dd", "mkfs", "fdisk", "parted", "wipefs"}
_NETWORK_WRITE = {"curl", "wget", "nc", "ncat", "ssh", "scp", "rsync", "ftp", "telnet"}
_GIT_DESTRUCTIVE = {"clean", "reset", "checkout", "rebase", "filter-branch", "gc", "prune"}
_PKG_GLOBAL = {"pip", "pip3", "npm", "yarn", "pnpm", "gem", "cargo", "brew", "apt", "apt-get"}

_SPLIT = re.compile(r"(\|\||&&|[|;\n])")


def _tokens(cmd: str) -> List[str]:
    out: List[str] = []
    for part in _SPLIT.split(cmd):
        part = part.strip()
        if not part or part in ("|", "||", "&&", ";", "\n"):
            continue
        try:
            out.extend(shlex.split(part, comments=False))
        except ValueError:
            out.extend(part.split())
    return out


def _resolve(p: str) -> str:
    try:
        return str(Path(os.path.expandvars(os.path.expanduser(p))).resolve())
    except (OSError, ValueError, RuntimeError):
        return p


def is_catastrophic_target(path: str, home: Optional[Path] = None) -> bool:
    """A target that is absolute, and is a system root or a credential store."""
    if not path or path in ("-", ""):
        return False
    if path in ("*", "/*", "~", "~/", "~/*", "$HOME", "${HOME}", "$HOME/*"):
        return True
    resolved = _resolve(path)
    home = home or Path.home()
    if resolved.rstrip("/") in ("", "/") and path.startswith(("/", "~", "$")):
        return True
    for root in _PROTECTED_ROOTS:
        if root == "/":
            continue
        if resolved == root or resolved.startswith(root + "/"):
            # /tmp and a project under /opt are ordinary; only a bare write to
            # the root itself is catastrophic. Sub-paths are CONFIRM, not deny.
            return resolved == root
    for sub in _HOME_SUBDIRS:
        target = str(home / sub)
        if resolved == target or resolved.startswith(target + os.sep):
            return True
    return False


def classify(cmd: str, cwd: Optional[Path] = None, deny_paths: Sequence[str] = ()) -> dict:
    """Return {level, reason, targets}. Pure, deterministic, no I/O beyond path resolution."""
    cmd = (cmd or "").strip()
    if not cmd:
        return {"level": SAFE, "reason": "empty command", "targets": []}

    low = cmd.lower()
    cwd = Path(cwd or Path.cwd())
    home = Path.home()
    targets: List[str] = []
    reasons: List[str] = []
    level = SAFE

    def bump(new: str, why: str) -> None:
        nonlocal level
        if ORDER[new] > ORDER[level]:
            level = new
        reasons.append(why)

    for extra in deny_paths:
        if extra and extra in cmd:
            bump(CATASTROPHIC, "touches a path you listed in deny_paths")

    # Catastrophic shapes, independent of parsing success.
    if re.search(r"(^|\s)rm\s+(-\w*\s+)*-\w*[rf]", cmd) or re.search(r"(^|\s)rm\s+-[rf]{1,2}\s", cmd):
        bump(CONFIRM, "recursive or forced delete")
    if re.search(r"\brm\s+(-[a-zA-Z]+\s+)*(/|~|\$HOME|/\*|~/\*|\*)\s*$", cmd):
        bump(CATASTROPHIC, "delete of a root, home or wildcard target")
    if re.search(r"\b(mkfs|dd)\b.*\bof=/dev/", cmd):
        bump(CATASTROPHIC, "writes directly to a block device")
    if ">" in cmd or ">>" in cmd:
        m = re.search(r">>?\s*([^\s;&|]+)", cmd)
        if m:
            t = m.group(1)
            targets.append(t)
            if is_catastrophic_target(t, home):
                bump(CATASTROPHIC, "redirect truncates a protected file")
            else:
                bump(LOW, "redirect overwrites a file")

    toks = _tokens(cmd)
    for i, tok in enumerate(toks):
        base = os.path.basename(tok)
        if base in _HARD_DESTRUCTIVE:
            bump(CONFIRM, "%s destroys data irrecoverably" % base)
        elif base in _DESTRUCTIVE_CMDS:
            bump(LOW, "%s can modify files" % base)
        if base in _INTERPRETERS and any(a in ("-c", "-e", "--eval", "-r") for a in toks):
            bump(CONFIRM, "runs inline code the classifier cannot read")
        if base == "find" and any(a in ("-delete", "-exec", "-execdir", "-ok") for a in toks):
            bump(CONFIRM, "find is deleting or executing")
        if base in _NETWORK_WRITE:
            bump(CONFIRM, "%s reaches the network" % base)
        if base in _PKG_GLOBAL and any(a in ("-g", "--global", "--user") for a in toks):
            bump(CONFIRM, "installs packages outside the project")
        if base == "git" and i + 1 < len(toks):
            sub = toks[i + 1]
            if sub in _GIT_DESTRUCTIVE:
                bump(CONFIRM, "git %s discards work" % sub)
            if sub == "push" and any(a in ("-f", "--force", "--force-with-lease") for a in toks):
                bump(CONFIRM, "force-push rewrites published history")
        if tok.startswith("/") or tok.startswith("~") or tok.startswith("$HOME"):
            targets.append(tok)
            if is_catastrophic_target(tok, home):
                bump(CATASTROPHIC, "targets a protected path")
        if base in ("sudo", "doas", "su"):
            bump(CONFIRM, "escalates privileges")

    # Inside the project directory and under git, a delete is recoverable.
    if level == CONFIRM and "rm" in toks and cwd.joinpath(".git").exists():
        inside = all(
            (t.startswith("-") or _resolve(t).startswith(str(cwd)) or not t.startswith("/"))
            for t in targets
        )
        if inside:
            level = LOW
            reasons.append("recoverable via git, target inside the working directory")

    return {
        "level": level,
        "reason": "; ".join(dict.fromkeys(reasons)) or "no destructive potential detected",
        "targets": targets,
    }
