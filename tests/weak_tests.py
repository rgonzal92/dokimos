"""Find tests that cannot fail for the right reason: no assertion, only trivial ones, or only mock checks.

Run `python tests/weak_tests.py FILE...` to check test files.
"""

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
CHECKING_CALLS = {"raises", "warns", "fail", "deprecated_call"}
Function = ast.FunctionDef | ast.AsyncFunctionDef


def called(node: ast.AST) -> set[str]:
    names = set()
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            func = call.func
            names.add(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
    return names


def trivial(check: ast.Assert) -> bool:
    """`assert x is not None`, `assert isinstance(...)` or a constant prove almost nothing."""
    test = check.test
    if isinstance(test, ast.Constant):
        return True
    if isinstance(test, ast.Call) and getattr(test.func, "id", "") == "isinstance":
        return True
    return (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.IsNot)
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value is None
    )


def checks(function: ast.AST, helpers: set[str]) -> str | None:
    """Return why a test is weak, or None when it checks behavior."""
    asserts = [node for node in ast.walk(function) if isinstance(node, ast.Assert)]
    calls = called(function)
    if any(not trivial(a) for a in asserts) or calls & (CHECKING_CALLS | helpers):
        return None
    if asserts:
        return "only trivial asserts (is not None, isinstance, a constant)"
    if any(name.startswith(("assert_called", "assert_any_call", "assert_awaited")) for name in calls):
        return "only checks that a mock was called; check the observable result instead"
    return "asserts nothing"


def functions(tree: ast.AST) -> Iterator[Function]:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield node


def asserting_helpers(tree: ast.AST) -> set[str]:
    """Names of non-test functions in the file that check something, directly or through each other."""
    helpers: set[str] = set()
    others = [f for f in functions(tree) if not f.name.startswith("test_")]
    while True:
        more = {f.name for f in others if f.name not in helpers and checks(f, helpers) is None}
        if not more:
            return helpers
        helpers |= more


def weak(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    helpers = asserting_helpers(tree)
    name = path.relative_to(ROOT).as_posix()
    return [
        f"{name}:{f.lineno} {f.name}: {why}"
        for f in functions(tree)
        if f.name.startswith("test_") and (why := checks(f, helpers))
    ]


def main(args: list[str]) -> int:
    found = []
    for arg in args:
        path = Path(arg).resolve()
        if path.is_relative_to(TESTS) and path.name.startswith("test_") and path.suffix == ".py":
            found += weak(path)
    print(*found, sep="\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
