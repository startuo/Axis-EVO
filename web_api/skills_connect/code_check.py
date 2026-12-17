"""Isolated child for pure-Python exercises. Never put the work directory on sys.path."""
import ast
import builtins
import json
import sys
from types import SimpleNamespace
import unittest

# This is intentionally a small language for pure functions, not a Python hosting service.
SAFE_NAMES = """abs all any bool bytes chr dict divmod enumerate filter float frozenset int
    isinstance len list map max min ord pow range reversed round set slice sorted str sum tuple zip
    AssertionError ArithmeticError Exception IndexError KeyError TypeError ValueError ZeroDivisionError"""
SAFE = {key: getattr(builtins, key) for key in SAFE_NAMES.split()}
BLOCKED_ATTRS = frozenset({
    "format", "format_map",
    "gi_frame", "gi_code", "gi_yieldfrom",
    "cr_frame", "cr_code", "cr_await",
    "ag_frame", "ag_code", "ag_await",
    "f_back", "f_locals", "f_globals", "f_builtins", "f_code",
    "tb_frame", "tb_next",
})


class Denied(Exception):
    pass


def restrict(event, args):
    if event == "open" or event.startswith(("socket.", "os.", "subprocess.", "ctypes.", "winreg.", "shutil.")):
        raise Denied


def validate(tree, test):
    for node in ast.walk(tree):
        if isinstance(node, (ast.ImportFrom, ast.Import)) and node not in tree.body:
            raise Denied
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Match)):
            raise Denied
        if isinstance(node, ast.Name) and node.id.startswith("__") and node.id != "__name__":
            raise Denied
        if isinstance(node, ast.Attribute) and (node.attr.startswith("_") or node.attr in BLOCKED_ATTRS
                                                or not isinstance(node.ctx, ast.Load)):
            raise Denied
        if isinstance(node, ast.FunctionDef) and (node.name.startswith("__") or node.decorator_list):
            raise Denied
        if isinstance(node, ast.ClassDef):
            if (not test or node not in tree.body or node.decorator_list or node.keywords or len(node.bases) != 1
                    or ast.unparse(node.bases[0]) not in ("TestCase", "unittest.TestCase")):
                raise Denied
            for method in node.body:
                if isinstance(method, ast.Expr) and isinstance(method.value, ast.Constant):
                    continue
                if not isinstance(method, ast.FunctionDef) or not method.name.startswith("test"):
                    raise Denied


def load(sources, name, *, test=False):
    tree = ast.parse(sources[name], "<exercise>")
    validate(tree, test)
    scope = {"__builtins__": dict(SAFE), "__name__": "fixture"}
    if test:
        scope["__builtins__"]["__build_class__"] = builtins.__build_class__
    actions = []
    for node in tree.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            actions.append(node)
            continue
        if not test or getattr(node, "level", 0):
            raise Denied
        for alias in node.names:
            module = node.module if isinstance(node, ast.ImportFrom) else alias.name
            if not module or not module.isidentifier() or alias.name.startswith("_") or alias.name == "*":
                raise Denied
            if module == "unittest":
                values = {"TestCase": unittest.TestCase}
            else:
                target = module + ".py"
                if target not in sources or target == name:
                    raise Denied
                values = load(sources, target)
            if isinstance(node, ast.ImportFrom):
                if alias.name not in values:
                    raise Denied
                obj = values[alias.name]
            else:
                obj = SimpleNamespace(**values)
            scope[alias.asname or alias.name] = obj
    tree.body = actions
    exec(compile(tree, "<exercise>", "exec"), scope)
    return {k: v for k, v in scope.items() if not k.startswith("_")}


def run():
    sources = json.loads(sys.stdin.buffer.read())
    sys.addaudithook(restrict)
    values = load(sources, sys.argv[1], test=True)
    sources.clear()
    suite = unittest.TestSuite()
    for obj in values.values():
        if isinstance(obj, type) and issubclass(obj, unittest.TestCase) and obj is not unittest.TestCase:
            suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(obj))
    if not suite.countTestCases():
        raise Denied
    result = unittest.TestResult()
    suite.run(result)
    return int(not result.wasSuccessful() or bool(result.skipped))


if __name__ == "__main__":
    try:
        status = run()
    except (SyntaxError, NameError, TypeError, ValueError, AssertionError):
        status = 1
    except BaseException:
        status = 2
    sys.exit(status)
