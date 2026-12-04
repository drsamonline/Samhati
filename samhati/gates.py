"""The four risk tiers, and the question that stands in front of each.

pico's rule, kept literally: the model may only *propose*. Nothing executes
because a model said so — it executes because it matched a rule, passed a gate,
and (for exec and destructive) a human or an explicit policy said yes.

Tiers, weakest first:
    read         no side effect                     allow
    write        creates or changes a file          allow, undo registered
    exec         runs a process                     ask (allowlist can pre-approve)
    destructive  deletes, force-pushes, leaves box  deny by default, never auto
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, Optional, Set

from . import risk

READ, WRITE, EXEC, DESTRUCTIVE = "read", "write", "exec", "destructive"
TIERS = (READ, WRITE, EXEC, DESTRUCTIVE)
RANK = {t: i for i, t in enumerate(TIERS)}

ALLOW, ASK, DENY = "allow", "ask", "deny"


class Denied(RuntimeError):
    pass


class Gate:
    """Decides whether a proposed tool call may run.

    `prompter` is called with (question, default) and returns True/False. In
    non-interactive mode it is None and anything not explicitly allowed is denied —
    a headless run must never be able to grant itself permission.
    """

    def __init__(self, permissions: Optional[Dict[str, str]] = None,
                 prompter: Optional[Callable[[str, bool], bool]] = None,
                 exec_allowlist: Optional[Set[str]] = None,
                 deny_paths=None):
        perms = {"read": ALLOW, "write": ALLOW, "exec": ASK, "destructive": DENY}
        perms.update(permissions or {})
        self.permissions = {k: str(v).lower() for k, v in perms.items()}
        self.prompter = prompter
        self.exec_allowlist = set(exec_allowlist or ())
        self.deny_paths = list(deny_paths or ())
        self.granted: Set[str] = set()      # tiers the user said "always" to
        self.decisions = []                 # the audit trail

    def _policy(self, tier: str) -> str:
        if tier in self.granted:
            return ALLOW
        return self.permissions.get(tier, ASK)

    def check(self, tier: str, description: str, detail: Optional[Dict[str, Any]] = None) -> bool:
        detail = detail or {}
        policy = self._policy(tier)

        # Stage 1: the deterministic classifier can only ever make things stricter.
        if tier == EXEC:
            verdict = risk.classify(detail.get("command", ""), deny_paths=self.deny_paths)
            detail["risk"] = verdict
            if verdict["level"] == risk.CATASTROPHIC:
                self._record(tier, description, False, "catastrophic: " + verdict["reason"])
                raise Denied("refused: %s (%s: %s)" % (description, verdict["level"], verdict["reason"]))
            if verdict["level"] == risk.CONFIRM and policy == ALLOW:
                policy = ASK
            if verdict["level"] in (risk.SAFE, risk.LOW) and policy == ASK:
                head = (detail.get("command") or "").split()[0] if detail.get("command") else ""
                if head in self.exec_allowlist:
                    policy = ALLOW

        if tier == DESTRUCTIVE:
            if policy == ALLOW and not detail.get("confirmed"):
                policy = ASK

        if policy == ALLOW:
            self._record(tier, description, True, "policy allow")
            return True
        if policy == DENY:
            self._record(tier, description, False, "policy deny")
            raise Denied("refused by policy (%s): %s" % (tier, description))
        if self.prompter is None:
            self._record(tier, description, False, "no prompter in non-interactive mode")
            raise Denied(
                "needs confirmation but this run is non-interactive (%s): %s. "
                "Re-run interactively, or set permissions.%s to \"allow\"." % (tier, description, tier))

        question = "Allow %s?  %s" % (tier, description)
        ok = bool(self.prompter(question, tier == WRITE))
        self._record(tier, description, ok, "asked")
        if not ok:
            raise Denied("declined by you: " + description)
        return True

    def grant(self, tier: str) -> None:
        self.granted.add(tier)

    def _record(self, tier: str, what: str, allowed: bool, why: str) -> None:
        self.decisions.append({"tier": tier, "what": what, "allowed": allowed, "why": why})


def cli_prompter(question: str, default: bool = True) -> bool:
    suffix = "[Y/n/a]" if default else "[y/N/a]"
    try:
        raw = input("%s %s " % (question, suffix)).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    if raw in ("a", "always"):
        return True
    if not raw:
        return default
    return raw in ("y", "yes")


def is_interactive() -> bool:
    return bool(os.environ.get("SAMHATI_INTERACTIVE")) or _tty()


def _tty() -> bool:
    try:
        import sys
        return sys.stdin.isatty() and sys.stdout.isatty()
    except Exception:
        return False
