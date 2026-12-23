"""Limits stated by hand-written C# checks on the parameters of an action or handler.

Only a branch that always ends in a new exception or an error response is known to refuse an input.
"""

import re
from collections.abc import Iterator

from ast_grep_py import SgNode

from dokimos.codemap import _limits
from dokimos.core.obligations import stated_limit

REFUSAL = re.compile(
    r"\breturn\s+(?:(?:Typed)?Results\.)?(?:(?:Forbid|Unauthorized|Challenge|BadRequest|ValidationProblem|"
    r"Conflict|UnprocessableEntity|Problem|NotFound)\s*\(|StatusCode\s*\(\s*(?:\w+\.)*(?:Status)?[45]\d\d)"
)


_LIMITING = re.compile(rf"throw\s+new\s+(?:\w+\.)*\w*Exception\b|{REFUSAL.pattern}")
_STEPPED = ("postfix_unary_expression", "prefix_unary_expression")
_NUMBER = re.compile(r"(-?(?:\d+|\d*\.\d+))[mMdDfFlLuU]?")
_DATE = re.compile(r"new Date(?:Only|Time)\(\s*(\d{4}),\s*(\d{1,2}),\s*(\d{1,2})\s*\)")


_MEASURED = re.compile(r"(?:[Ss]tring|.*\]|.*>)\??", re.S)


def _limit(node: SgNode) -> str:
    text = node.text()
    if day := _DATE.fullmatch(text):
        return f"{day[1]}-{int(day[2]):02}-{int(day[3]):02}"
    return stated_limit(number[1]) if (number := _NUMBER.fullmatch(text)) else ""


def _only_refuses(branch: SgNode) -> bool:
    """Whether a branch always ends in a new exception or an error response, with no other way out."""
    steps = [c for c in branch.children() if c.is_named()] if branch.kind() == "block" else [branch]
    exits = list(branch.find_all(any=[{"kind": "return_statement"}, {"kind": "throw_statement"}]))
    return bool(steps and exits == steps[-1:] and _LIMITING.match(steps[-1].text()))


def _changed(method: SgNode) -> set[str]:
    """Every name and path the method writes to, or hands to a call that can."""
    changed = {node.text().strip("+-") for node in method.find_all(any=[{"kind": k} for k in _STEPPED])}
    for change in method.find_all(kind="assignment_expression"):
        if left := change.field("left"):
            changed |= {" ".join(part.split()) for part in left.text().strip("()").split(",")}
    changed.update(re.findall(r"\b(?:ref|out)\s+([\w.]+)", (method.field("body") or method).text()))
    return changed


def _refusals(method: SgNode) -> Iterator[SgNode]:
    """The conditions under which a method throws or returns an error at once."""
    body = method.field("body")
    for guard in body.children() if body else ():
        test, branch = guard.field("condition"), guard.field("consequence")
        if guard.kind() == "if_statement" and test and branch and _only_refuses(branch):
            yield test
            guard = guard.field("alternative") or test
        if guard.find(kind="return_statement"):
            return


def input_limits(method: SgNode) -> list[_limits.Rule]:
    """Limits on the method's parameters and their properties, taken from what it refuses."""
    params = method.field("parameters")
    inputs = {
        name.text(): (p.field("type") or p).text()
        for p in (params.children() if params else ())
        if (name := p.field("name"))
    }
    changed = _changed(method)

    def fixed(path: list[str]) -> bool:
        """Whether the path starts at an input and nothing on the way to it was written."""
        steps = {".".join(path[:end]) for end in range(1, len(path) + 1)}
        return path[0] in inputs and not steps & changed

    def field(node: SgNode) -> str:
        """The input behind a path. Text and lists have a length, other types a property of that name."""
        path = node.text().split(".")
        known = fixed(path) and all(part.isidentifier() for part in path)
        measured = len(path) > 2 or len(path) == 2 and _MEASURED.fullmatch(inputs.get(path[0], ""))
        return path[-2 if measured and path[-1] in {"Length", "Count"} else -1] if known else ""

    def fact(node: SgNode) -> _limits.Rule | None:
        call = re.fullmatch(r'Regex\.IsMatch\(\s*([\w.]+),\s*@"(\^[^"]*\$)"\s*\)', node.text())
        name = call[1].rpartition(".") if call else ("", "", "")
        return (name[2], "regex", call[2]) if call and fixed(call[1].split(".")) else None

    read = _limits.Reader(field, _limit, fact)
    return _limits.settled(
        r for test in _refusals(method) for r in _limits.required(test, read, refused=True)
    )
