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


KNOWN_NAME = ".samhati/known-secrets.json"


class Hit:
    __slots__ = ("rule", "severity", "commit", "file", "line", "evidence", "known")

    def __init__(self, rule: str, severity: str, commit: str, file: str, line: int,
                 evidence: str):
        self.rule = rule
        self.severity = severity
        self.commit = commit
        self.file = file
        self.line = line
        self.evidence = evidence
        self.known = False

    def key(self) -> Tuple[str, str]:
        # one finding per secret, whatever commit it was added in
        return (self.rule, self.evidence)

    @property
    def fingerprint(self) -> str:
        """Stable across commits and line moves: the rule and the evidence, hashed."""
        import hashlib
        return hashlib.sha256(("%s\x00%s" % self.key()).encode("utf-8")).hexdigest()[:24]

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


def load_known(root: Optional[Path] = None) -> set:
    import json
    path = Path(root or Path.cwd()) / KNOWN_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return set(data.get("known") or [])


def acknowledge(root: Optional[Path] = None, hits: Sequence[Hit] = (),
                path: Optional[Path] = None) -> Optional[Path]:
    """Record findings as known, so the next scan reports only what is new.

    A tool that cannot tell a test fixture from a live key will keep reporting the
    fixture forever, and a report that never changes is a report nobody reads. This is
    how you tell it once.
    """
    import json
    root = Path(root or Path.cwd())
    target = Path(path or (root / KNOWN_NAME))
    known = load_known(root) | {h.fingerprint for h in hits}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"version": 1, "known": sorted(known),
                                  "note": "Findings acknowledged as deliberate. Delete an "
                                          "entry to make it report again."},
                                 indent=2) + "\n", encoding="utf-8")
    return target


def annotate(hits: Sequence[Hit], root: Optional[Path] = None) -> Sequence[Hit]:
    known = load_known(root)
    for hit in hits:
        hit.known = hit.fingerprint in known
    return hits


def split(hits: Sequence[Hit]) -> Tuple[List[Hit], List[Hit]]:
    """(new, acknowledged)."""
    return [h for h in hits if not h.known], [h for h in hits if h.known]


def report(hits: Sequence[Hit], limit: int = 40) -> str:
    if not hits:
        return ("no secrets in git history. That means the patterns and the entropy check "
                "found nothing —\nnot that the history is clean; a credential with an "
                "unusual shape will pass both.")
    fresh, old = split(hits)
    by_rule: Dict[str, int] = {}
    for hit in fresh:
        by_rule[hit.rule] = by_rule.get(hit.rule, 0) + 1
    if fresh:
        rows = ["%d new secret(s) in history: %s" % (
            len(fresh), ", ".join("%s x%d" % (k, v) for k, v in sorted(by_rule.items()))), ""]
    else:
        rows = ["no new secrets in history — %d acknowledged finding(s) unchanged" % len(old), ""]
    for hit in fresh[:limit]:
        rows.append(hit.one_line())
        rows.append("    %s" % hit.evidence[:140])
    if len(fresh) > limit:
        rows.append("... and %d more" % (len(fresh) - limit))
    if old:
        rows.append("")
        rows.append("%d acknowledged as deliberate (see %s). Delete an entry there to make "
                    "it report again." % (len(old), KNOWN_NAME))
    rows += ["",
             "Deleting the file did not delete the secret: it is in every clone and every",
             "reflog. Rotate the credential first — that is the fix. Rewriting history is",
             "damage control and breaks every fork; do it only after rotating."]
    return "\n".join(rows)


def to_json(hits: Sequence[Hit]) -> str:
    import json
    return json.dumps([h.as_dict() for h in hits], indent=2)
