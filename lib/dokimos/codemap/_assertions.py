"""Read the matcher calls of a Playwright test. Static evidence never gives a live verdict (ADR-0012)."""

import re
from collections.abc import Iterator

from ast_grep_py import SgNode

from dokimos.codemap import _addresses as _addr
from dokimos.codemap import ts
from dokimos.core.sanitize import evidence_text, shown, spec_text
from dokimos.store import codemap_store as store

_SUMMARIES, _SUMMARY_CHARS = 8, 120


def body(call: SgNode) -> SgNode | None:
    args = call.field("arguments")
    if args:
        for arg in args.children():
            if arg.kind() in ("arrow_function", "function_expression"):
                return arg.field("body")
    return None


def _callback(node: SgNode) -> SgNode | None:
    return next((a for a in node.ancestors() if a.kind() == "arrow_function" or a.field("parameters")), None)


def step_body(call: SgNode) -> SgNode | None:
    fn = call.field("function")
    return body(call) if fn and fn.text() == "test.step" else None


def _step_call(callback: SgNode) -> SgNode | None:
    args = callback.parent()
    call = args.parent() if args else None
    return call if call and step_body(call) == callback.field("body") else None


def _exited(node: SgNode, *, include_conditional: bool) -> Iterator[SgNode]:
    """A return ends its own callback. An uncaught throw also exits each awaiting step or test."""
    thrown = node.kind() == "throw_statement"
    while (callback := _callback(node)) and (block := callback.field("body")):
        if include_conditional and _addr.scope(node) != block:
            return
        if thrown and not ts.escapes(node, block):
            return
        yield block
        if not thrown or not (call := _step_call(callback)):
            return
        parent = call.parent()
        if not parent or parent.kind() != "await_expression":
            return
        node = call


def _skipped_step(call: SgNode, fn: SgNode, *, include_conditional: bool) -> SgNode | None:
    """Recognize skip on the step callback's own first parameter."""
    receiver = fn.field("object")
    guard = (_addr.args(call) or ["true"])[0]
    if not receiver or guard == "false":
        return None
    if not (callback := _callback(call)) or not _step_call(callback):
        return None
    step = callback.field("body")
    if include_conditional and (guard != "true" or _addr.scope(call) != step):
        return None
    parameter = callback.field("parameter")
    if params := callback.field("parameters"):
        parameter = next(
            (p.field("pattern") for p in params.children() if p.kind() == "required_parameter"), None
        )
    return step if parameter and parameter.text() == ts.expression_value(receiver).text() else None


def reachable_calls(block: SgNode, *, include_conditional: bool = False) -> Iterator[SgNode]:
    """Keep calls up to and including an exit expression in each callback.

    A possible exit disqualifies later evidence. A test modifier still matters if it can run.
    """
    ends: dict[SgNode, int] = {}

    events = ("call_expression", "return_statement", "throw_statement")
    for node in block.find_all(any=[{"kind": kind} for kind in events]):
        if ends and any(a in ends and node.range().start.index >= ends[a] for a in node.ancestors()):
            continue
        if node.kind() != "call_expression":
            for scope in _exited(node, include_conditional=include_conditional):
                ends[scope] = node.range().end.index
            continue
        fn = node.field("function")
        if (
            fn
            and (prop := fn.field("property"))
            and prop.text() == "skip"
            and (step := _skipped_step(node, fn, include_conditional=include_conditional))
        ):
            ends[step] = node.range().end.index
        yield node


def _matcher(call: SgNode) -> str:
    """Name the matcher of an `expect(...).to*` or `expect(...).not.to*` call."""
    fn = call.field("function")
    name = fn.field("property") if fn else None
    target = fn.field("object") if fn else None
    if target and (negated := target.field("property")) and negated.text() == "not":
        target = target.field("object")
    maker = target.field("function") if target else None
    if not name or not target or not maker or maker.text() != "expect" or not _addr.nodes(target):
        return ""
    return name.text() if re.fullmatch(r"to[A-Z]\w*", name.text()) else ""


def checks(block: SgNode) -> Iterator[tuple[SgNode, str]]:
    """Yield the matcher calls that always run in a test body, including those in its `test.step` blocks."""

    def home(code: SgNode) -> SgNode | None:
        return code if code.kind() == "statement_block" else code.parent()

    scopes = [home(block)]
    for call in reachable_calls(block):
        if _addr.scope(call) not in scopes:
            continue
        if step := step_body(call):
            scopes.append(home(step))
        elif matcher := _matcher(call):
            yield call, matcher


def one_line(text: str) -> str:
    """Join a call split across lines the way it reads on one line."""
    text = re.sub(r"(?<=[(\[])\s*\n\s*|,?\s*\n\s*(?=[)\].])", "", text)
    return " ".join(text.split())


def _summary(call: SgNode, matcher: str) -> str:
    text = call.text()
    for comment in call.find_all(kind="comment"):
        text = text.replace(comment.text(), "")
    text = spec_text(one_line(text))
    if text == "[withheld]":
        return f"[withheld] {shown(matcher)}"
    text = evidence_text(text)
    return text if len(text) <= _SUMMARY_CHARS else text[: _SUMMARY_CHARS - 1] + "…"


def summarize(seeds: store.Seeds, block: SgNode) -> None:
    """Save what a test asserts beside the first route it visits."""
    for i, (path, test) in enumerate(seeds):
        if isinstance(test, store.SpecTest):
            found = list(dict.fromkeys(_summary(*check) for check in checks(block)))
            kept = tuple(found[:_SUMMARIES])
            seeds[i] = path, store.SpecTest(test.title, test.line, kept, len(found) - len(kept))
            return
