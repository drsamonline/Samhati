"""One place where a path becomes a string.

Windows separates with a backslash. Every report, index and graph in Samhati keys on
forward slashes, because that is what a user reads and what a diff shows. Normalising in
one helper is the difference between "the import graph works" and "the import graph works
on the machine I happened to test on".
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

StrPath = Union[str, Path]


def rel(path: StrPath, root: StrPath) -> str:
    """A project-relative POSIX path, or the original string if it is outside the root."""
    p = Path(path)
    base = Path(root)
    try:
        return p.resolve().relative_to(base.resolve()).as_posix()
    except (ValueError, OSError):
        try:
            return p.relative_to(base).as_posix()
        except (ValueError, OSError):
            return p.as_posix()


def key(path: StrPath) -> str:
    """A comparison key: the same file on either platform produces the same string."""
    return Path(path).as_posix()


def posix(value: Optional[str]) -> Optional[str]:
    return value.replace("\\", "/") if isinstance(value, str) else value
