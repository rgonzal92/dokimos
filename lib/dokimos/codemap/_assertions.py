"""Read the matcher calls of a Playwright test. Static evidence never gives a live verdict (ADR-0012)."""

import re
from collections.abc import Iterator

from ast_grep_py import SgNode

from dokimos.codemap import _addresses as _addr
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
    for call in block.find_all(kind="call_expression"):
        if _addr.scope(call) not in scopes:
            continue
        fn = call.field("function")
        if fn and fn.text() == "test.step" and (step := body(call)):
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
