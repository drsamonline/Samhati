#!/usr/bin/env python3
"""Assert Samhati has no required third-party imports.

An optional dependency is an import inside a `try` whose handlers catch ImportError —
that is the idiom for "use this if it is there". Anything else must be standard library,
because "zero dependencies" is a claim the README makes and CI has to hold it to.

    python3 scripts/stdlib_only.py            # exit 1 and name the offenders
    python3 scripts/stdlib_only.py some/file.py  # check one file (the tests do)
"""
import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "samhati"

def _scan_stdlib():
    """The names of the standard library THIS interpreter ships.

    Used only where `sys.stdlib_module_names` does not exist (Python 3.9). The
    hand-written list this replaces had drifted: it was missing `dataclasses`
    (3.7+), so on 3.9 the guard called a file that imports it third-party and the
    py3.9 job went red while every other interpreter was green. A list of the
    standard library that a human maintains will always drift; the interpreter
    knows its own library, so ask it.
    """
    import sysconfig

    names = set(sys.builtin_module_names)
    paths = sysconfig.get_paths()
    for key in ("stdlib", "platstdlib"):
        base = paths.get(key)
        if not base:
            continue
        root = pathlib.Path(base)
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if entry.name in ("site-packages", "dist-packages", "__pycache__", "lib-dynload"):
                continue
            if entry.is_dir():
                if (entry / "__init__.py").is_file():
                    names.add(entry.name)
            elif entry.suffix == ".py":
                names.add(entry.stem)
        # Extension modules live in lib-dynload on the Debian layout and beside
        # the pure-Python files on the macOS/Windows ones.
        for dynload in (root / "lib-dynload", root):
            if not dynload.is_dir():
                continue
            for entry in dynload.glob("*.so"):
                names.add(entry.name.split(".")[0])
    return names


def stdlib_names():
    """`sys.stdlib_module_names` where it exists, the interpreter's own scan otherwise."""
    names = set(getattr(sys, "stdlib_module_names", ()))
    return names if names else _scan_stdlib()


STDLIB = stdlib_names()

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


def _label(path: pathlib.Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def offenders(path: pathlib.Path) -> list:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as e:
        return ["%s: cannot parse: %s" % (_label(path), e)]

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
                        bad.append("%s:%d: %s" % (_label(path), child.lineno, top))
            elif isinstance(child, ast.ImportFrom):
                top = (child.module or "").split(".")[0]
                if child.level:                  # relative import inside the package
                    top = "samhati"
                if top not in ALLOWED and not optional:
                    bad.append("%s:%d: %s" % (_label(path), child.lineno, top))
            walk(child, is_optional)

    walk(tree, False)
    return bad


def main(argv=None) -> int:
    """`stdlib_only.py` checks the package; `stdlib_only.py <path>...` checks what
    it is given, which is how the tests point it at a temp file."""
    targets = [pathlib.Path(a) for a in (argv if argv is not None else sys.argv[1:])]
    problems = []
    paths = []
    for target in targets or [PACKAGE]:
        paths.extend(sorted(target.rglob("*.py")) if target.is_dir() else [target])
    for path in paths:
        problems.extend(offenders(path))
    if problems:
        print("\n".join(problems))
        print("\nrequired third-party imports found: %d" % len(problems))
        return 1
    print("stdlib only — no required third-party imports")
    return 0


if __name__ == "__main__":
    sys.exit(main())
