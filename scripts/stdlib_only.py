#!/usr/bin/env python3
"""Assert Samhati has no required third-party imports.

An optional dependency is an import inside a `try` whose handlers catch ImportError —
that is the idiom for "use this if it is there". Anything else must be standard library,
because "zero dependencies" is a claim the README makes and CI has to hold it to.

    python3 scripts/stdlib_only.py            # exit 1 and name the offenders
    python3 scripts/stdlib_only.py --selftest # the 3.9 fallback list covers every import
"""
import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "samhati"

STDLIB = set(getattr(sys, "stdlib_module_names", ()))
#: The standard library as Python 3.9 has it, for the interpreter that has no
#: `sys.stdlib_module_names` (3.10+ only). CI runs this script on 3.9 through 3.13, so the
#: list is only exercised on the oldest job — which is how `dataclasses` was missing from
#: it and turned the 3.9 job red on 2026-12-31 (`samhati/approval.py:40: dataclasses`).
#: `--selftest` scans the package against THIS list on every interpreter, so the gap is
#: caught on 3.12 the moment it appears.
FALLBACK_39 = set("""abc argparse ast asyncio base64 bisect builtins bz2 calendar cmath cmd
    codecs collections concurrent configparser contextlib copy csv ctypes dataclasses datetime decimal
    difflib dis email enum errno fnmatch fractions functools gc getpass glob gzip hashlib
    heapq hmac html http imaplib importlib inspect io ipaddress itertools json keyword linecache
    locale logging lzma mailbox math mimetypes mmap multiprocessing netrc numbers operator os
    pathlib pickle pkgutil platform plistlib pprint queue quopri random re readline reprlib
    runpy sched secrets select selectors shlex shutil signal site smtplib socket socketserver
    sqlite3 ssl stat statistics string struct subprocess sys sysconfig tarfile tempfile textwrap
    threading time timeit token tokenize traceback tracemalloc types typing unicodedata
    unittest urllib uuid venv warnings wave weakref webbrowser xml zipfile zlib
    __future__ _thread""".split())

if not STDLIB:                                   # Python 3.9 has no stdlib_module_names
    STDLIB = set(FALLBACK_39)

ALLOWED = STDLIB | {"samhati", "__future__"}


def _catches_import_error(handlers) -> bool:
    for handler in handlers:
        if handler.type is None:
            return True
        names = []
        node = handler.type
        if isinstance(node, ast.Tuple):
            names = [getattr(e, "id", "") for e in node.elts]
        else:
            names = [getattr(node, "id", "")]
        if any(name in ("ImportError", "ModuleNotFoundError", "Exception", "BaseException")
               for name in names):
            return True
    return False


def offenders(path: pathlib.Path) -> list:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as e:
        return ["%s: cannot parse: %s" % (path, e)]

    bad = []

    def walk(node, optional: bool) -> None:
        for child in ast.iter_child_nodes(node):
            is_optional = optional
            if isinstance(child, ast.Try) and _catches_import_error(child.handlers):
                is_optional = True
            if isinstance(child, ast.Import):
                for alias in child.names:
                    top = alias.name.split(".")[0]
                    if top not in ALLOWED and not optional:
                        bad.append("%s:%d: %s" % (path.relative_to(ROOT), child.lineno, top))
            elif isinstance(child, ast.ImportFrom):
                top = (child.module or "").split(".")[0]
                if child.level:                  # relative import inside the package
                    top = "samhati"
                if top not in ALLOWED and not optional:
                    bad.append("%s:%d: %s" % (path.relative_to(ROOT), child.lineno, top))
            walk(child, is_optional)

    walk(tree, False)
    return bad


def selftest() -> int:
    """Scan the package against the Python 3.9 fallback list, on whatever interpreter runs.

    On 3.10+ the real `sys.stdlib_module_names` is used and the fallback never runs, so a
    module missing from it stays invisible until the 3.9 job fails. This runs the same
    `offenders()` with the fallback as the whole stdlib and names what it lacks.
    """
    global ALLOWED
    saved = ALLOWED
    ALLOWED = set(FALLBACK_39) | {"samhati", "__future__"}
    try:
        problems = []
        for path in sorted(PACKAGE.rglob("*.py")):
            problems.extend(offenders(path))
    finally:
        ALLOWED = saved
    if problems:
        print("the Python 3.9 fallback stdlib list is missing:")
        print("\n".join(problems))
        return 1
    print("python 3.9 fallback stdlib list covers every import in the package")
    return 0


def main() -> int:
    if "--selftest" in sys.argv[1:]:
        return selftest()
    problems = []
    for path in sorted(PACKAGE.rglob("*.py")):
        problems.extend(offenders(path))
    if problems:
        print("\n".join(problems))
        print("\nrequired third-party imports found: %d" % len(problems))
        return 1
    print("stdlib only — no required third-party imports")
    return 0


if __name__ == "__main__":
    sys.exit(main())
