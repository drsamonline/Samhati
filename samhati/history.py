"""A secret in git history is not fixed by deleting the file.

`samhati audit` reads the working tree. That catches a key in a file today and misses the
key that was committed in March and removed in April — which is still in every clone, still
in the reflog, and still valid until someone rotates it.

This walks `git log -p` and reports what it finds. Two rules keep it usable:

  report once per secret, not once per commit   — the same key in forty commits is one key
  never print the secret                        — you get the commit, the file and a mask

What it cannot do: tell you whether the key is still live. Rotation is the fix; deleting
history is damage control.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import audit

# The secret rules from the working-tree scanner, which are the ones that matter in a diff.
SECRET_RULES = [r for r in audit.RULES if r[0].startswith("secret-")]
COMMIT_RE = re.compile(r"^commit ([0-9a-f]{7,40})")
HEADER_RE = re.compile(r"^(Author|Date|CommitDate|Merge):\s*(.+)$")
FILE_RE = re.compile(r"^\+\+\+ b/(.+)$")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class Hit:
    __slots__ = ("rule", "severity", "commit", "file", "line", "evidence")

    def __init__(self, rule: str, severity: str, commit: str, file: str, line: int,
                 evidence: str):
        self.rule = rule
        self.severity = severity
        self.commit = commit
        self.file = file
        self.line = line
        self.evidence = evidence

    def key(self) -> Tuple[str, str]:
        # one finding per secret, whatever commit it was added in
        return (self.rule, self.evidence)

    def as_dict(self) -> dict:
        return {"rule": self.rule, "severity": self.severity, "commit": self.commit,
                "file": self.file, "line": self.line, "evidence": self.evidence}

    def one_line(self) -> str:
        return "%s  %s:%d  [%s] %s" % (self.commit[:8], self.file, self.line,
                                       self.severity.upper(), self.rule)


def _git(root: Path, *args: str, timeout: int = 120) -> Tuple[int, str]:
    try:
        proc = subprocess.run(["git", *args], cwd=str(root), capture_output=True,
                              text=True, timeout=timeout,
                              errors="replace")
        return proc.returncode, (proc.stdout or "")
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def is_repo(root: Path) -> bool:
    code, _ = _git(root, "rev-parse", "--git-dir", timeout=15)
    return code == 0


def scan(root: Optional[Path] = None, since: Optional[str] = None,
         max_commits: int = 2000, include_entropy: bool = True) -> List[Hit]:
    """Every secret ever added, deduplicated, newest commit first."""
    root = Path(root or Path.cwd())
    if not is_repo(root):
        return []
    args = ["log", "-p", "--all", "--no-color", "--no-ext-diff", "--unified=0",
            "--max-count=%d" % max(1, max_commits)]
    if since:
        args.append("--since=%s" % since)
    code, text = _git(root, *args)
    if code != 0:
        return []

    hits: List[Hit] = []
    seen = set()
    commit = "unknown"
    file = ""
    line_no = 0

    for raw in text.splitlines():
        m = COMMIT_RE.match(raw)
        if m:
            commit = m.group(1)
            continue
        m = FILE_RE.match(raw)
        if m:
            file = m.group(1)
            continue
        m = HUNK_RE.match(raw)
        if m:
            line_no = int(m.group(1))
            continue
        if not raw.startswith("+") or raw.startswith("+++"):
            continue
        added = raw[1:]
        line_no += 1
        for rule_id, severity, _langs, rx, _message, _fix in SECRET_RULES:
            if rx.search(added):
                hit = Hit(rule_id, severity, commit, file, line_no, audit._mask(added.strip()))
                if hit.key() not in seen:
                    seen.add(hit.key())
                    hits.append(hit)
                break
        else:
            if include_entropy:
                for candidate in re.findall(r"""['"]([A-Za-z0-9+/=_\-]{24,})['"]""", added):
                    if audit.entropy(candidate) >= 4.4:
                        hit = Hit("secret-high-entropy", audit.MEDIUM, commit, file, line_no,
                                  audit._mask(added.strip()))
                        if hit.key() not in seen:
                            seen.add(hit.key())
                            hits.append(hit)
                        break
    return hits


def report(hits: Sequence[Hit], limit: int = 40) -> str:
    if not hits:
        return ("no secrets in git history. That means the patterns and the entropy check "
                "found nothing —\nnot that the history is clean; a credential with an "
                "unusual shape will pass both.")
    by_rule: Dict[str, int] = {}
    for hit in hits:
        by_rule[hit.rule] = by_rule.get(hit.rule, 0) + 1
    rows = ["%d secret(s) in history: %s" % (
        len(hits), ", ".join("%s x%d" % (k, v) for k, v in sorted(by_rule.items()))), ""]
    for hit in hits[:limit]:
        rows.append(hit.one_line())
        rows.append("    %s" % hit.evidence[:140])
    if len(hits) > limit:
        rows.append("... and %d more" % (len(hits) - limit))
    rows += ["",
             "Deleting the file did not delete the secret: it is in every clone and every",
             "reflog. Rotate the credential first — that is the fix. Rewriting history is",
             "damage control and breaks every fork; do it only after rotating."]
    return "\n".join(rows)


def to_json(hits: Sequence[Hit]) -> str:
    import json
    return json.dumps([h.as_dict() for h in hits], indent=2)
