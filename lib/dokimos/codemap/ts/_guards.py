"""Limits stated by hand-written TypeScript checks: ranges, dates, patterns and named comparisons.

Only three shapes are known to refuse an input, so only they state a limit: a new error that leaves
the function, a validator that answers only true or false or parses its input into nothing, and an
error message written out for the user. A shape that is close to one of them states nothing.
"""

import re
from collections.abc import Callable, Iterator

from ast_grep_py import SgNode

from dokimos.codemap import _limits
from dokimos.codemap.ts._inputs import _writes
from dokimos.codemap.ts._modules import expression_value, names
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import Symbol
from dokimos.core.obligations import stated_limit

_VALID_NAME = re.compile(r"(?:(?:is|has)?[vV]alid|validate)(?:[A-Z]|$)")
_PARSE_NAME = re.compile(r"parse(?:[A-Z]|$)")
_FAULT = re.compile(r"error|invalid|fail|reject|message|issue|problem|reason", re.I)
_WHOLE = re.compile(r"/\^.*\$/[a-z]*", re.S)
_BOOLEAN_CALL = re.compile(
    r"(?:.*\.)?(?:test|includes|some|every|startsWith|endsWith|(?:is|has)[A-Z]\w*)|Boolean", re.S
)
_NEW_ERROR = re.compile(r"throw\s+(?:new\s+(?:\w+\.)*\w*(?:Error|Exception)\b|(?:[A-Z]\w*)?Error\()")
_CONVERT = re.compile(r"Number|parseInt|parseFloat|Number\.parse(?:Int|Float)")
_ERROR_CALL = re.compile(r"(?:\w+\.)*(?:set|show)\w*Errors?|toast\.error")
_SENTENCE = re.compile(r"""["'`]\S+\s.*["'`]""", re.S)
_DATE = re.compile(r"""new Date\(\s*["'](\d{4}-\d\d-\d\d)["']\s*\)""")
_TERM = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_RESPONSE_FIELDS = frozenset({"status", "statusCode", "readyState"})
_NOTHING = frozenset({"null", "undefined", "NaN"})
_COMPARED = frozenset({"<", "<=", ">", ">=", "==", "===", "!=", "!==", "in", "instanceof"})
_BRANCHES = frozenset(
    "if_statement for_statement for_in_statement while_statement do_statement switch_statement".split()
)
_NESTED = frozenset("arrow_function function_expression function_declaration method_definition".split())


def limit(node: SgNode) -> str:
    """A number or a calendar date written in the source."""
    text = node.text()
    match = _DATE.fullmatch(text)
    return stated_limit(match[1] if match else text)


def states(root: SgNode) -> set[str]:
    """Component state, which holds what the user entered."""
    return {match["VALUE"].text() for match in root.find_all(pattern="const [$VALUE,$SET]=useState($$$)")}


def _own(body: SgNode, *, callbacks: bool = False) -> Iterator[SgNode]:
    """Everything one function runs itself, without the functions written inside it.

    `callbacks` adds the unnamed functions it passes to others, such as the body of a `map`.
    """

    def parts(node: SgNode) -> list[SgNode]:
        every = callbacks and node.kind() == "arguments"
        return [child for child in reversed(node.children()) if every or child.kind() not in _NESTED]

    waiting = parts(body)
    while waiting:
        yield (node := waiting.pop())
        waiting += parts(node)


def _returned(node: SgNode) -> SgNode | None:
    return next(filter(SgNode.is_named, node.children()), None)


def _steps(branch: SgNode | None) -> list[SgNode]:
    if not branch or branch.kind() != "statement_block":
        return [branch] if branch else []
    return [c for c in branch.children() if c.is_named() and c.kind() != "comment"]


def _boolean(value: SgNode) -> bool:
    """Whether an expression can only be true or false, so no part of it is a message."""
    waiting = [value]
    while waiting:
        node = expression_value(waiting.pop())
        sides, fn = _limits.operands(node), node.field("function")
        if sides and sides[1] in {"&&", "||"}:
            waiting += [sides[0], sides[2]]
        elif sides:
            if sides[1] not in _COMPARED:
                return False
        elif fn:
            if not _BOOLEAN_CALL.fullmatch(fn.text()):
                return False
        elif node.text() not in {"true", "false"} and not (
            node.kind() == "unary_expression" and node.text().startswith("!")
        ):
            return False
    return True


def _message(step: SgNode) -> bool:
    """Whether a statement does nothing but show the user an error that is written out right there."""
    call = _returned(step)
    fn, args = (call.field("function"), arguments(call)) if call else (None, [])
    return bool(fn and args and _ERROR_CALL.fullmatch(fn.text()) and _written(args[-1]))


def _written(value: SgNode) -> bool:
    """Whether a message is a sentence in the source, or an object that holds nothing else."""
    if value.kind() != "object":
        return bool(_SENTENCE.fullmatch(value.text()))
    pairs = [c for c in value.children() if c.is_named() and c.kind() != "comment"]
    parts = [pair.field("value") if pair.kind() == "pair" else None for pair in pairs]
    return bool(parts) and all(part and _SENTENCE.fullmatch(part.text()) for part in parts)


def _escapes(thrown: SgNode, body: SgNode) -> bool:
    """Whether an error leaves the function. Each `catch` on its way must throw again at its end."""
    inner = thrown
    for parent in thrown.ancestors():
        if inner == body:
            break
        if parent.kind() == "try_statement":
            handler, last = parent.field("handler"), parent.field("finalizer")
            again = _steps(handler.field("body"))[-1:] if handler else []
            rethrown = bool(again) and again[0].kind() == "throw_statement"
            if handler and parent.field("body") == inner and not rethrown:
                return False
            if last and any(step.kind() == "return_statement" for step in _own(last)):
                return False
        inner = parent
    return True


class _Checks:
    def __init__(self, fn: SgNode, body: SgNode, state: set[str], name: str) -> None:
        params = fn.field("parameters")
        found = [p.field("pattern") or p for p in params.children() if p.is_named()] if params else []
        found += [single] if (single := fn.field("parameter")) else []
        self._changed = changed = _writes(body)
        self._body = body
        self._inputs = {name for p in found for name in names(p) if not changed[name]} | state
        self._nodes = list(_own(body))
        for node in self._nodes:
            if node.kind() == "variable_declarator" and (ident := node.field("name")):
                if changed[ident.text()] == 1 and self._converted(node.field("value")):
                    self._inputs.add(ident.text())
        self._read = _limits.Reader(self._field, limit, self._fact)
        self._tested = self._conditions()
        self._boolean = self._validates(fn, name)
        self._parses = bool(_PARSE_NAME.match(name)) and not _FAULT.search(name) and self._only(self._parsed)
        self._rejects = {"false"} if self._boolean else _NOTHING if self._parses else frozenset()

    def _validates(self, fn: SgNode, name: str) -> bool:
        """Whether the function answers true for a valid input and false for any other."""
        shape, params = fn.field("return_type"), fn.field("parameters")
        if _FAULT.search(name + (shape.text() if shape else "")):
            return False
        if shape and shape.kind() == "type_predicate_annotation" and params:
            return bool(re.search(r":\s*(?:unknown|any)\b", params.text())) and self._only(lambda _: True)
        return bool(_VALID_NAME.match(name)) and self._only(_boolean)

    def _only(self, fits: Callable[[SgNode], bool]) -> bool:
        """Whether the function always ends in an answer, and each of its answers fits."""
        if self._body.kind() != "statement_block":
            return fits(self._body)
        last = _steps(self._body)[-1:]
        values = [_returned(n) for n in self._nodes if n.kind() == "return_statement"]
        ends = bool(last) and last[0].kind() == "return_statement"
        return ends and all(value and fits(value) for value in values)

    def _parsed(self, value: SgNode) -> bool:
        """Whether an answer is the input itself, nothing, or the input under a condition."""
        value = expression_value(value)
        kept, lost = value.field("consequence"), value.field("alternative")
        if value.kind() == "ternary_expression" and kept and lost:
            return self._given(kept) and lost.text() in _NOTHING
        return value.text() in _NOTHING or self._given(value)

    def _conditions(self) -> set[str]:
        """The names and paths that the function's own conditions compare."""
        tests = (n.field("condition") for n in (self._body, *self._nodes))
        named = {"identifier", "member_expression"}
        found = (node for test in tests if test for node in (test, *_own(test)))
        return {node.text() for node in found if node.kind() in named}

    def _given(self, node: SgNode) -> bool:
        """Whether a value is the input that the conditions check, perhaps converted or trimmed."""
        fn = node.field("function") if node.kind() == "call_expression" else None
        source = fn.field("object") if fn else node
        if self._converted(node):
            source = arguments(node)[0]
        text = source.text() if source else ""
        return text in self._tested and text.partition(".")[0] in self._inputs

    def _converted(self, value: SgNode | None) -> bool:
        fn = value.field("function") if value and value.kind() == "call_expression" else None
        args = arguments(value) if value and fn and _CONVERT.fullmatch(fn.text()) else []
        return bool(args and args[0].text() in self._inputs)

    def _field(self, node: SgNode) -> str:
        path = node.text().split(".") if _TERM.fullmatch(node.text()) else [""]
        written = any(self._changed[".".join(path[:end])] for end in range(2, len(path) + 1))
        if written or path[0] not in self._inputs or path[-1] in _RESPONSE_FIELDS:
            return ""
        return path[-2] if len(path) > 1 and path[-1] == "length" else path[-1]

    def _fact(self, node: SgNode) -> _limits.Rule | None:
        fn, args = node.field("function"), arguments(node)
        field = self._field(args[0]) if fn and len(args) == 1 else ""
        if not fn or not field:
            return None
        if fn.text() in {"Number.isInteger", "Number.isSafeInteger"}:
            return field, "int", ""
        pattern, method = fn.field("object"), fn.field("property")
        if pattern and method and method.text() == "test" and _WHOLE.fullmatch(pattern.text()):
            return field, "regex", pattern.text()
        return None

    def returned(self, value: SgNode) -> Iterator[_limits.Rule]:
        """The limits in the answer of a validator or a parser. Any other function states none."""
        value = expression_value(value)
        choice = value.kind() == "ternary_expression"
        test = value.field("condition") if choice and self._parses else value
        if test and (self._parses if choice else self._boolean):
            yield from _limits.required(test, self._read)

    def _refuses(self, branch: SgNode) -> bool:
        """Whether a branch only throws an error, shows one, or answers that the input is not valid."""
        steps = _steps(branch)
        exits = [n for n in (branch, *_own(branch)) if n.kind() in {"return_statement", "throw_statement"}]
        if not steps or exits != steps[-1:]:
            return False
        if steps[-1].kind() == "throw_statement":
            return bool(_NEW_ERROR.match(steps[-1].text())) and _escapes(steps[-1], self._body)
        value = _returned(steps[-1])
        nothing = not value or value.text() in _NOTHING | {"false"}
        shown = _message(steps[-1]) or nothing and len(steps) > 1 and _message(steps[-2])
        return shown or bool(value and value.text() in self._rejects)

    def _straight(self) -> Iterator[SgNode]:
        """Each statement that runs on every call, outside branches and loops, in source order."""
        waiting = [self._body]
        while waiting:
            node = waiting.pop()
            if node.kind() in {"statement_block", "try_statement"}:
                waiting += reversed(node.children())
            else:
                yield node

    def _accepts(self, node: SgNode) -> bool:
        """Whether a statement can end the function without a refusal, so later checks see fewer inputs."""
        values = (_returned(n) for n in _own(node) if n.kind() == "return_statement")
        return any(not value or value.text() not in self._rejects for value in values)

    def rules(self) -> Iterator[_limits.Rule]:
        for node in self._straight():
            if node.kind() == "return_statement":
                if value := _returned(node):
                    yield from self.returned(value)
                return
            if node.kind() not in _BRANCHES:
                continue
            test, branch, other = (node.field(k) for k in ("condition", "consequence", "alternative"))
            if node.kind() == "if_statement" and test and branch and self._refuses(branch):
                yield from _limits.required(test, self._read, refused=True)
                if other and self._accepts(other):
                    return
            elif self._accepts(node):
                return


def _sum(node: SgNode) -> str:
    """A name or a plain sum of names and numbers, such as `days - grace`."""
    parts = []
    while (sides := _limits.operands(node)) and sides[1] in {"-", "+"}:
        parts += [_term(sides[2]), sides[1]]
        node = sides[0]
    parts.append(_term(node))
    return " ".join(reversed(parts)) if all(parts) else ""


def _term(node: SgNode) -> str:
    return node.text() if _TERM.fullmatch(node.text()) else stated_limit(node.text())


def _named_check(node: SgNode) -> _limits.Rule | None:
    """A constant that names one side of a fixed limit, such as `const late = days - grace >= 5`."""
    name, value = node.field("name"), node.field("value")
    sides = _limits.operands(value) if value else None
    if not name or not sides or sides[1] not in {"<", "<=", ">", ">="}:
        return None
    left, number = _sum(sides[0]), limit(sides[2])
    if not _TERM.match(left) or not number or left.endswith(".length") and number == "0":
        return None
    return name.text(), "when", f"{left} {sides[1]} {number}"


def rules(item: Symbol, fn: SgNode, state: set[str]) -> None:
    """Add the limits a function's own checks state about its inputs."""
    if not (body := fn.field("body")):
        return
    checks = _Checks(fn, body, state, item.name)
    found = checks.rules() if body.kind() == "statement_block" else checks.returned(body)
    constants = (n for n in _own(body, callbacks=True) if n.kind() == "variable_declarator")
    item.rules.extend(_limits.settled([*found, *filter(None, map(_named_check, constants))]))
