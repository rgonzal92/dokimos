"""Compare accessible identities within a document."""

import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from playwright.async_api import ElementHandle, Error, Locator, Page

from dokimos.core.models import MacroStep, opt_str, split_ref


@asynccontextmanager
async def disposed(handle: ElementHandle) -> AsyncIterator[ElementHandle]:
    try:
        yield handle
    finally:
        with suppress(Error):
            await handle.dispose()


async def control_snapshot(page: Page, element: Locator) -> list[Any]:
    """Restore Playwright's page-wide references after reading one control."""
    tree: list[Any] = await element.aria_snapshot_json(mode="ai", timeout=500)
    await page.aria_snapshot_json(mode="ai")
    return tree


def absence(step: MacroStep) -> bool:
    return step.op == "check" and bool(re.fullmatch(r"hidden|count=0+", opt_str(step.value) or ""))


MOVED = (
    "An earlier entry may have moved the records, so this action could reach another one. Take a fresh "
    "Snapshot first, even after a goto. Until then use only a Ref or role selector for a control that the "
    "page names once, outside rows, list items and repeated record groups."
)
PASSIVE = ("wait", "check", "field_state")
FIELDS = frozenset({"textbox", "searchbox", "combobox", "spinbutton"})
RECORDS = ("row", "listitem")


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


def _enter(control: dict[str, Any], value: str) -> None:
    """Put an entered value into a tree."""
    options = list(_options(control))
    for option in options:
        option.pop("selected", None)
    if match := next((option for option in options if option.get("name", "") == value), None):
        match["selected"] = True
    elif value:
        control["text"] = value
    else:
        control.pop("text", None)


class Identities:
    """Keep only fingerprints of accessible labels and the row containing each control."""

    def __init__(self, tree: list[Any]) -> None:
        self._entry: tuple[str, str, list[Any]] = "", "", []
        rows: dict[str, int] = {}
        labels: dict[str, int] = {}
        contents: dict[int, int] = {}
        remaining = 20000

        def visit(node: Any, row: int, depth: int) -> int:
            nonlocal remaining
            remaining -= 1
            if depth > 128 or remaining < 0:
                raise ValueError("Accessible tree too large to verify references. Narrow the page.")
            if isinstance(node, str):
                return hash(node)
            raw, role, position = node.get("ref", ""), node["role"], remaining
            label = hash((role, node.get("name"), node.get("text")))
            if role in RECORDS:
                row = position
            chosen = (
                [o.get("name") for o in _options(node) if o.get("selected")] if role == "combobox" else []
            )
            parts = [visit(child, row, depth + 1) for child in node.get("children", ())]
            content = hash((label, tuple(chosen), tuple(parts)))
            if role in RECORDS:
                contents[position] = content
            if raw:
                labels[raw], rows[raw] = label, row
            return content

        for node in tree:
            visit(node, 0, 0)
        self._known = {raw: (label, contents.get(rows[raw], 0)) for raw, label in labels.items()}

    def __contains__(self, raw: str) -> bool:
        return raw in self._known

    def same(self, raw: str, live: "Identities") -> bool:
        return raw in self and live._known.get(raw) == self._known[raw]

    async def enter(
        self, raw: str, value: str, tree: list[Any], write: Callable[[], Awaitable[str | None]]
    ) -> None:
        """Write into one control, then let its row be read while it holds exactly that value."""
        chosen = await write()
        if raw in self:
            self._entry = raw, " ".join((value if chosen is None else chosen).split()), tree

    def confirm(self, now: list[Any], live: "Identities") -> None:
        """Accept the last entry on the first later page that shows exactly its value."""
        (raw, value, tree), self._entry = self._entry, ("", "", [])
        path = _path(tree, raw)
        if not path:
            return
        before = Identities(tree)
        *containers, control = path
        _enter(control, value)
        for was, seen in zip(containers, _path(now, raw), strict=False):
            if was["role"] not in RECORDS:
                was["name"] = seen.get("name")
        wanted = Identities(tree)
        for ref in self._known.keys() & wanted._known.keys():
            if self.same(ref, before) and wanted.same(ref, live):
                self._known[ref] = wanted._known[ref]
