"""Keep production functions and modules small. Today's oversized code is frozen: it may shrink, never grow.

Run `python tests/size_budget.py FILE...` to check files, or `--shrink` to lower the frozen numbers.
"""

import ast
import json
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tests" / "size_baseline.json"
SOURCES = (ROOT / "lib", ROOT / "hooks")
FUNCTION_LINE_LIMIT = 40
COMPLEXITY_LIMIT = 10
PARAM_LIMIT = 6
MODULE_LINE_LIMIT = 500
LIMITS = {"lines": FUNCTION_LINE_LIMIT, "complexity": COMPLEXITY_LIMIT, "params": PARAM_LIMIT}
LABELS = {"lines": "code lines", "complexity": "branches (complexity)", "params": "parameters"}
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
BRANCHES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.match_case)  # near mccabe

Sizes = dict[str, dict[str, int]]


def own_nodes(function: ast.AST) -> Iterator[ast.AST]:
    """Walk a function's own code, leaving nested functions and classes to be measured on their own."""
    for child in ast.iter_child_nodes(function):
        if not isinstance(child, SCOPES):
            yield child
            yield from own_nodes(child)


def complexity(function: ast.AST) -> int:
    return 1 + sum(isinstance(node, BRANCHES) for node in own_nodes(function))


def code_lines(function: ast.FunctionDef | ast.AsyncFunctionDef, source: list[str]) -> int:
    body = function.body
    if len(body) > 1 and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    lines = set(range(body[0].lineno, (function.end_lineno or body[-1].lineno) + 1))
    for node in ast.walk(function):
        if node is not function and isinstance(node, SCOPES):
            lines -= set(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return sum(1 for n in lines if source[n - 1].strip() and not source[n - 1].strip().startswith("#"))


def params(function: ast.FunctionDef | ast.AsyncFunctionDef, method: bool) -> int:
    names = [a.arg for a in (*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs)]
    return len(names) - (1 if method and names and names[0] in ("self", "cls") else 0)


def measure(path: Path) -> tuple[Sizes, dict[str, int]]:
    """Return every metric for each function and the module, keyed `path::Qual.name`, plus each key's line."""
    text = path.read_text()
    source = text.splitlines()
    name = path.relative_to(ROOT).as_posix()
    sizes: Sizes = {name: {"lines": len(source)}}
    where = {name: 1}

    def visit(node: ast.AST, prefix: str, in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.", True)
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                key = f"{name}::{prefix}{child.name}"
                sizes[key] = {
                    "lines": code_lines(child, source),
                    "complexity": complexity(child),
                    "params": params(child, in_class),
                }
                where[key] = child.lineno
                visit(child, f"{prefix}{child.name}.", False)
            else:
                visit(child, prefix, in_class)

    visit(ast.parse(text), "", False)
    return sizes, where


def limit(key: str, metric: str) -> int:
    return LIMITS[metric] if "::" in key else MODULE_LINE_LIMIT


def oversized(sizes: Sizes) -> Sizes:
    over = {key: {m: v for m, v in metrics.items() if v > limit(key, m)} for key, metrics in sizes.items()}
    return {key: metrics for key, metrics in over.items() if metrics}


def load() -> Sizes:
    return json.loads(BASELINE.read_text()) if BASELINE.is_file() else {}


def violations(sizes: Sizes, where: dict[str, int], frozen: Sizes) -> list[str]:
    found = []
    for key, metrics in oversized(sizes).items():
        for metric, value in metrics.items():
            cap = frozen.get(key, {}).get(metric)
            if cap is None or value > cap:
                path, _, function = key.partition("::")
                was = f", frozen at {cap}" if cap else ""
                label = LABELS.get(metric, "lines")
                what = f"{function or 'module'}: {value} {label} > {limit(key, metric)}{was}"
                found.append(f"{path}:{where[key]} {what}. Split it into smaller pieces.")
    return found


def stale(sizes: Sizes, frozen: Sizes) -> list[str]:
    """Frozen entries that shrank or went away, so the baseline can tighten."""
    over = oversized(sizes)
    return [
        f"{key} {metric}"
        for key, metrics in frozen.items()
        for metric, cap in metrics.items()
        if over.get(key, {}).get(metric, 0) < cap
    ]


def measure_all() -> tuple[Sizes, dict[str, int]]:
    sizes: Sizes = {}
    where: dict[str, int] = {}
    for root in SOURCES:
        for path in sorted(root.rglob("*.py")):
            more, lines = measure(path)
            sizes |= more
            where |= lines
    return sizes, where


def shrink() -> None:
    """Lower each frozen number to today's size. Never raises one and never adds an entry."""
    over, frozen = oversized(measure_all()[0]), load()
    kept = {
        key: {m: min(cap, over[key][m]) for m, cap in metrics.items() if m in over.get(key, {})}
        for key, metrics in frozen.items()
    }
    BASELINE.write_text(json.dumps({k: v for k, v in kept.items() if v}, indent=1, sort_keys=True) + "\n")


def main(args: list[str]) -> int:
    if args == ["--shrink"]:
        shrink()
        return 0
    frozen = load()
    found = []
    for arg in args:
        path = Path(arg).resolve()
        if path.suffix == ".py" and any(path.is_relative_to(root) for root in SOURCES) and path.is_file():
            found += violations(*measure(path), frozen)
    print(*found, sep="\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
