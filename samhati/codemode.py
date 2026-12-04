"""Code mode: the model writes a program, the host runs a restricted subset of it.

Twenty file reads are twenty round trips and twenty copies of the same boilerplate. A
program does it in one:

    for path in grep_files("TODO"):
        print(path, len(read_file(path)))

That is what this is. Not a general interpreter, and not a sandbox for untrusted code —
it is a **restriction on what the model's program may express**. Only the node types in
ALLOWED are interpreted. There is no import, no class, no attribute access outside a small
whitelist, no dunder, no file handle, no network. Tool calls go through the same gate as
every other tool.

Read the allowlist before you trust it: a language that cannot express an import cannot
import.
"""
from __future__ import annotations

import ast
import json
from typing import Any, Callable, Dict, List, Optional

MAX_PROGRAM_BYTES = 20_000
MAX_STEPS = 20_000
MAX_CALLS = 200
MAX_OUTPUT = 20_000

# Node types the interpreter will execute. Anything else is refused with its name, so the
# model learns the boundary instead of guessing at it.
ALLOWED_NODES = {
    "Module", "Expr", "Assign", "AugAssign", "For", "If", "While", "Break", "Continue",
    "Pass", "Call", "Name", "Constant", "List", "Tuple", "Dict", "Set", "Subscript",
    "Slice", "BinOp", "UnaryOp", "BoolOp", "Compare", "IfExp", "ListComp", "DictComp",
    "SetComp", "GeneratorExp", "JoinedStr", "FormattedValue", "Starred", "keyword",
    "comprehension",   # the lowercase node inside every comprehension
    "Attribute", "Load", "Store", "Add", "Sub", "Mult", "Div", "FloorDiv", "Mod", "Pow",
    "USub", "UAdd", "Not", "And", "Or", "Eq", "NotEq", "Lt", "LtE", "Gt", "GtE", "In",
    "NotIn", "Is", "IsNot",
}

REFUSED_NODES = {
    "Import": "no imports: the tools are already in scope",
    "ImportFrom": "no imports: the tools are already in scope",
    "FunctionDef": "no function definitions: write the loop directly",
    "AsyncFunctionDef": "no async: tools are synchronous",
    "ClassDef": "no classes",
    "Lambda": "no lambdas: write the loop directly",
    "Global": "no global",
    "Nonlocal": "no nonlocal",
    "Try": "no try/except: check the value a tool returned",
    "With": "no with: there are no file handles to manage",
    "Raise": "no raise",
    "Delete": "no delete",
    "Yield": "no generators",
    "Await": "no await: tools are synchronous",
}

# Attribute access is only allowed on these, and never on a dunder.
SAFE_ATTRIBUTES = {
    "str": {"lower", "upper", "strip", "lstrip", "rstrip", "split", "rsplit", "splitlines",
            "startswith", "endswith", "replace", "join", "find", "rfind", "count", "format"},
    "list": {"append", "extend", "pop", "sort", "reverse", "count", "index"},
    "dict": {"get", "keys", "values", "items", "update", "setdefault"},
    "set": {"add", "discard", "union", "intersection"},
}

BUILTINS: Dict[str, Any] = {
    "len": len, "str": str, "int": int, "float": float, "bool": bool, "list": list,
    "dict": dict, "set": set, "tuple": tuple, "sorted": sorted, "reversed": reversed,
    "min": min, "max": max, "sum": sum, "abs": abs, "round": round, "enumerate": enumerate,
    "range": range, "zip": zip, "any": any, "all": all, "repr": repr,
}


class CodeModeError(RuntimeError):
    pass


class Refused(CodeModeError):
    pass


class Budget(CodeModeError):
    pass


class Interpreter:
    """Walks an AST. Every step counts against a budget; nothing is unbounded."""

    def __init__(self, tools: Dict[str, Callable[..., Any]], limits: Optional[dict] = None):
        self.tools = tools
        self.output: List[str] = []
        self.calls: List[str] = []
        self.steps = 0
        self.max_steps = int((limits or {}).get("max_steps") or MAX_STEPS)
        self.max_calls = int((limits or {}).get("max_calls") or MAX_CALLS)
        self.max_output = int((limits or {}).get("max_output") or MAX_OUTPUT)
        self.env: Dict[str, Any] = dict(BUILTINS)
        self.env["print"] = self._print
        self.env["tool_names"] = sorted(tools)

    # -- budget ----------------------------------------------------------
    def _tick(self) -> None:
        self.steps += 1
        if self.steps > self.max_steps:
            raise Budget("step budget of %d exhausted — narrow the loop or the input"
                         % self.max_steps)

    def _print(self, *values: Any) -> None:
        text = " ".join(str(v) for v in values)
        if sum(len(x) for x in self.output) + len(text) > self.max_output:
            raise Budget("output budget of %d characters exhausted" % self.max_output)
        self.output.append(text)

    # -- static check ----------------------------------------------------
    def check(self, tree: ast.AST) -> None:
        for node in ast.walk(tree):
            name = type(node).__name__
            if name in REFUSED_NODES:
                raise Refused(REFUSED_NODES[name])
            if name not in ALLOWED_NODES:
                raise Refused("'%s' is not available in code mode" % name)
            if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
                raise Refused("attribute %r is private and not available" % node.attr)
            if isinstance(node, ast.Name) and node.id.startswith("__"):
                raise Refused("name %r is private and not available" % node.id)

    # -- execution -------------------------------------------------------
    def run(self, source: str) -> Dict[str, Any]:
        if len(source.encode("utf-8")) > MAX_PROGRAM_BYTES:
            raise Refused("program is larger than %d bytes" % MAX_PROGRAM_BYTES)
        try:
            tree = ast.parse(source, mode="exec")
        except SyntaxError as e:
            raise Refused("syntax error at line %s: %s" % (e.lineno, e.msg))
        self.check(tree)
        for statement in tree.body:
            self.exec_stmt(statement)
        return {"output": "\n".join(self.output), "calls": self.calls,
                "steps": self.steps, "variables": {
                    k: v for k, v in self.env.items()
                    if k not in BUILTINS and k not in ("print", "tool_names")}}

    def exec_body(self, body: List[ast.stmt]) -> None:
        for statement in body:
            self.exec_stmt(statement)

    def exec_stmt(self, node: ast.stmt) -> None:
        self._tick()
        kind = type(node).__name__
        if kind == "Expr":
            self.eval(node.value)
        elif kind == "Assign":
            value = self.eval(node.value)
            for target in node.targets:
                self.assign(target, value)
        elif kind == "AugAssign":
            current = self.eval(ast.Subscript(value=node.target, slice=ast.Constant(0),
                                              ctx=ast.Load())) if False else None
            target_name = getattr(node.target, "id", None)
            if target_name is None:
                raise Refused("only a plain name can be augmented")
            current = self.env.get(target_name, 0)
            self.env[target_name] = self.binop(node.op, current, self.eval(node.value))
        elif kind == "For":
            iterable = self.eval(node.iter)
            for item in iterable:
                self._tick()
                self.assign(node.target, item)
                try:
                    self.exec_body(node.body)
                except _Break:
                    break
                except _Continue:
                    continue
        elif kind == "While":
            guard = 0
            while self.eval(node.test):
                guard += 1
                if guard > self.max_steps:
                    raise Budget("while loop exceeded the step budget")
                try:
                    self.exec_body(node.body)
                except _Break:
                    break
                except _Continue:
                    continue
        elif kind == "If":
            self.exec_body(node.body if self.eval(node.test) else node.orelse)
        elif kind == "Break":
            raise _Break()
        elif kind == "Continue":
            raise _Continue()
        elif kind == "Pass":
            return
        else:
            raise Refused("'%s' is not executable in code mode" % kind)

    def assign(self, target: ast.expr, value: Any) -> None:
        if isinstance(target, ast.Name):
            self.env[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            values = list(value)
            if len(values) != len(target.elts):
                raise CodeModeError("cannot unpack %d values into %d names"
                                    % (len(values), len(target.elts)))
            for name, item in zip(target.elts, values):
                self.assign(name, item)
        elif isinstance(target, ast.Subscript):
            container = self.eval(target.value)
            key = self.eval(target.slice)
            container[key] = value
        else:
            raise Refused("cannot assign to '%s'" % type(target).__name__)

    def eval(self, node: ast.expr) -> Any:
        self._tick()
        kind = type(node).__name__
        if kind == "Constant":
            return node.value
        if kind == "Name":
            if node.id in self.env:
                return self.env[node.id]
            if node.id in self.tools:
                return self.tools[node.id]
            raise CodeModeError("name %r is not defined. Available tools: %s"
                                % (node.id, ", ".join(sorted(self.tools))))
        if kind == "List":
            return [self.eval(e) for e in node.elts]
        if kind == "Tuple":
            return tuple(self.eval(e) for e in node.elts)
        if kind == "Set":
            return {self.eval(e) for e in node.elts}
        if kind == "Dict":
            return {self.eval(k): self.eval(v) for k, v in zip(node.keys, node.values)}
        if kind == "Subscript":
            return self.eval(node.value)[self.eval(node.slice)]
        if kind == "Slice":
            return slice(self.eval(node.lower) if node.lower else None,
                         self.eval(node.upper) if node.upper else None,
                         self.eval(node.step) if node.step else None)
        if kind == "BinOp":
            return self.binop(node.op, self.eval(node.left), self.eval(node.right))
        if kind == "UnaryOp":
            value = self.eval(node.operand)
            op = type(node.op).__name__
            return -value if op == "USub" else (+value if op == "UAdd" else not value)
        if kind == "BoolOp":
            values = [self.eval(v) for v in node.values]
            return all(values) if type(node.op).__name__ == "And" else any(values)
        if kind == "Compare":
            left = self.eval(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                right = self.eval(comparator)
                if not self.compare(op, left, right):
                    return False
                left = right
            return True
        if kind == "IfExp":
            return self.eval(node.body if self.eval(node.test) else node.orelse)
        if kind in ("ListComp", "SetComp", "GeneratorExp", "DictComp"):
            return self.comprehension(node)
        if kind == "JoinedStr":
            return "".join(str(self.eval(v)) for v in node.values)
        if kind == "FormattedValue":
            value = self.eval(node.value)
            spec = self.eval(node.format_spec) if node.format_spec else ""
            return ("{:%s}" % spec).format(value) if spec else str(value)
        if kind == "Attribute":
            return self.attribute(self.eval(node.value), node.attr)
        if kind == "Call":
            return self.call(node)
        raise Refused("'%s' cannot be evaluated in code mode" % kind)

    def binop(self, op: ast.operator, left: Any, right: Any) -> Any:
        name = type(op).__name__
        if name == "Add":
            return left + right
        if name == "Sub":
            return left - right
        if name == "Mult":
            return left * right
        if name == "Div":
            return left / right
        if name == "FloorDiv":
            return left // right
        if name == "Mod":
            return left % right
        if name == "Pow":
            return left ** right
        raise Refused("operator %s is not available" % name)

    def compare(self, op: ast.cmpop, left: Any, right: Any) -> bool:
        name = type(op).__name__
        return {"Eq": lambda: left == right, "NotEq": lambda: left != right,
                "Lt": lambda: left < right, "LtE": lambda: left <= right,
                "Gt": lambda: left > right, "GtE": lambda: left >= right,
                "In": lambda: left in right, "NotIn": lambda: left not in right,
                "Is": lambda: left is right, "IsNot": lambda: left is not right,
                }.get(name, lambda: False)()

    def comprehension(self, node: ast.expr) -> Any:
        results: List[Any] = []
        pairs: List[tuple] = []

        def walk(index: int) -> None:
            if index >= len(node.generators):
                if isinstance(node, ast.DictComp):
                    pairs.append((self.eval(node.key), self.eval(node.value)))
                else:
                    results.append(self.eval(node.elt))
                return
            generator = node.generators[index]
            for item in self.eval(generator.iter):
                self._tick()
                self.assign(generator.target, item)
                if all(self.eval(condition) for condition in generator.ifs):
                    walk(index + 1)

        walk(0)
        if isinstance(node, ast.DictComp):
            return dict(pairs)
        if isinstance(node, ast.SetComp):
            return set(results)
        return results

    def attribute(self, value: Any, name: str) -> Any:
        if name.startswith("_"):
            raise Refused("attribute %r is private" % name)
        for kind, allowed in SAFE_ATTRIBUTES.items():
            if isinstance(value, {"str": str, "list": list, "dict": dict, "set": set}[kind]):
                if name in allowed:
                    return getattr(value, name)
                raise Refused("%s.%s is not available in code mode"
                              % (kind, name))
        if isinstance(value, dict) and name in ("get", "keys", "values", "items"):
            return getattr(value, name)
        raise Refused("attribute access %r is not available on %s"
                      % (name, type(value).__name__))

    def call(self, node: ast.Call) -> Any:
        func = self.eval(node.func)
        if not callable(func):
            raise CodeModeError("%r is not callable" % type(node.func).__name__)
        args = [self.eval(a) for a in node.args]
        kwargs = {k.arg: self.eval(k.value) for k in node.keywords if k.arg}
        is_tool = any(func is t for t in self.tools.values())
        if is_tool:
            name = next(n for n, t in self.tools.items() if t is func)
            if len(self.calls) >= self.max_calls:
                raise Budget("tool-call budget of %d exhausted" % self.max_calls)
            self.calls.append(name)
        return func(*args, **kwargs)


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


def run(source: str, tools: Dict[str, Callable[..., Any]],
        limits: Optional[dict] = None) -> Dict[str, Any]:
    """Execute a program against the tools. Returns output, calls, steps — or a refusal."""
    interpreter = Interpreter(tools, limits)
    try:
        result = interpreter.run(source)
        result["ok"] = True
        return result
    except Refused as e:
        return {"ok": False, "error": str(e), "kind": "refused",
                "output": "\n".join(interpreter.output), "calls": interpreter.calls}
    except Budget as e:
        return {"ok": False, "error": str(e), "kind": "budget",
                "output": "\n".join(interpreter.output), "calls": interpreter.calls}
    except CodeModeError as e:
        return {"ok": False, "error": str(e), "kind": "error",
                "output": "\n".join(interpreter.output), "calls": interpreter.calls}
    except Exception as e:                                  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "kind": "error",
                "output": "\n".join(interpreter.output), "calls": interpreter.calls}


def render(result: Dict[str, Any]) -> str:
    rows = []
    if result.get("output"):
        rows.append(result["output"])
    if not result.get("ok"):
        rows.append("\n[%s] %s" % (result.get("kind", "error"), result.get("error")))
    if result.get("calls"):
        rows.append("\n%d tool call(s): %s" % (len(result["calls"]),
                                               ", ".join(result["calls"][:12])))
    return "\n".join(rows) or "(no output)"


def to_json(result: Dict[str, Any]) -> str:
    return json.dumps(result, indent=2, default=str)
