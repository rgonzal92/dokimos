"""Compare accessible identities within a document."""

import re
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from contextlib import suppress
from typing import Any

from playwright.async_api import Error, Page

from dokimos.core.models import MacroStep, opt_str, split_ref


def absence(step: MacroStep) -> bool:
    return step.op == "check" and bool(re.fullmatch(r"hidden|count=0+", opt_str(step.value) or ""))


FIELDS = frozenset({"textbox", "searchbox", "combobox", "spinbutton"})


def ref_hint(labels: dict[str, str], name: str) -> str:
    """Name up to three delivered Refs that fit a selector, without repeating any page text."""
    wanted = " ".join(name.split())
    exact = [ref for ref, label in labels.items() if label == wanted]
    found = (exact or [ref for ref, label in labels.items() if wanted in label])[:3]
    if not found:
        return ""
    kind, (snapshot_id, _) = "a match" if exact else "a longer name", split_ref(found[0])
    names = ", ".join(split_ref(ref)[1] for ref in found)
    return (
        f" The last Snapshot listed {kind} as {names}. Check it and use that Ref with "
        f"snapshot_id={snapshot_id}."
    )


_AUTHOR_NAMED = "el => ['aria-label','aria-labelledby','title'].some(name => el.hasAttribute(name))"


def _path(nodes: list[Any], raw: str) -> list[dict[str, Any]]:
    """Return the nodes from the root down to one ref, or nothing."""
    for node in nodes:
        if isinstance(node, dict):
            if node.get("ref") == raw:
                return [node]
            if below := _path(node.get("children", []), raw):
                return [node, *below]
    return []


def _options(node: Any) -> Iterator[dict[str, Any]]:
    for child in node.get("children", ()):
        if isinstance(child, dict):
            if child["role"] == "option":
                yield child
            yield from _options(child)


def _enter(control: dict[str, Any], value: str) -> str:
    """Put an entered value into a tree and return the value it replaces."""
    old = str(control.get("text", ""))
    options = list(_options(control))
    for option in options:
        if option.pop("selected", False):
            old = option.get("name", "")
    if match := next((option for option in options if option.get("name", "") == value), None):
        match["selected"] = True
    elif value:
        control["text"] = value
    else:
        control.pop("text", None)
    return old


def _explained(before: str, old: str, value: str, now: str) -> bool:
    return any(
        " ".join(f"{before[:i]} {value} {before[i + len(old) :]}".split()) == now
        for i in range(len(before) + 1)
        if before.startswith(old, i)
    )


class Identities:
    """Keep only fingerprints of accessible labels and the row containing each control."""

    def __init__(self, tree: list[Any]) -> None:
        self._controls: dict[str, tuple[int, int]] = {}
        self._rows: Counter[int] = Counter()
        self._entered: set[int] = set()
        self._remaining = 20000
        for node in tree:
            self._visit(node, None, 0)

    def _visit(self, node: Any, row: list[str] | None, depth: int) -> int:
        self._remaining -= 1
        if depth > 128 or self._remaining < 0:
            raise ValueError("Accessible tree too large to verify references. Narrow the page.")
        if isinstance(node, str):
            return hash(node)
        raw, role = node.get("ref", ""), node["role"]
        label = hash((role, node.get("name"), node.get("text")))
        own = role in ("row", "listitem")
        members: list[str] | None = [] if own else row
        chosen = [o.get("name") for o in _options(node) if o.get("selected")] if role == "combobox" else []
        parts = [self._visit(child, members, depth + 1) for child in node.get("children", ())]
        content = hash((label, tuple(chosen), tuple(parts)))
        if raw:
            alone = members is None and role in FIELDS
            self._controls[raw] = label, label if alone else 0
            self._rows[label] += alone
            if members is not None:
                members.append(raw)
        if own and members is not None:
            self._rows[content] += 1
            for member in members:
                self._controls[member] = self._controls[member][0], content
        return content

    def __contains__(self, raw: str) -> bool:
        return raw in self._controls

    def stale(self, raw: str, live: "Identities", *, acting: bool = False) -> str:
        """Say why a ref no longer counts, or nothing.

        No page data proves that a row Dokimos wrote in still holds the same record
        (test_a_row_re_sorted_by_its_own_entry_never_sends_another_record). It can be
        read or filled further while it is the only one like it, but not acted on.
        """
        known = self._controls.get(raw)
        if not known or live._controls.get(raw) != known:
            return "changed"
        if known[1] in self._entered and (acting or live._rows[known[1]] != 1):
            return "its row was just filled"
        return ""

    async def enter(
        self, page: Page, raw: str, value: str, write: Callable[[], Awaitable[str | None]]
    ) -> None:
        """Write into one control, then expect exactly that value. Any other change stays stale."""
        tree: list[Any] = []
        with suppress(Error):
            tree = await page.aria_snapshot_json(mode="ai") if raw in self else []
        chosen = await write()
        with suppress(Error, LookupError, ValueError):
            if tree and not self.stale(raw, Identities(tree)):
                await self._expect(page, raw, " ".join((value if chosen is None else chosen).split()), tree)

    async def _expect(self, page: Page, raw: str, value: str, tree: list[Any]) -> None:
        before, now = Identities(tree), await page.aria_snapshot_json(mode="ai")
        *containers, control = _path(tree, raw)
        old = _enter(control, value)
        for was, seen in zip(containers, _path(now, raw), strict=False):
            name = seen.get("name", "")
            if was.get("name", "") != name and _explained(was.get("name", ""), old, value, name):
                if not await page.get_by_ref(seen["ref"]).evaluate(_AUTHOR_NAMED, timeout=500):
                    was["name"] = name
        wanted, live = Identities(tree), Identities(now)
        for ref, known in self._controls.items():
            new = wanted._controls.get(ref)
            if new and new != known == before._controls.get(ref) and live._controls.get(ref) == new:
                if live._rows[new[1]] == 1:
                    self._controls[ref] = new
                    self._entered.add(new[1])
