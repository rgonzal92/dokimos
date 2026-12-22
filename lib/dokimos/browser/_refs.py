"""Compare accessible identities within a document."""

import re
from collections.abc import AsyncIterator, Awaitable, Callable, Container, Iterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from playwright.async_api import ElementHandle, Error, Locator, Page

from dokimos.core.models import MacroStep, opt_str, split_ref
from dokimos.core.report import AttemptFailure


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


PASSIVE = ("wait", "check", "field_state")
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


def _refs(step: MacroStep) -> tuple[str, str]:
    return step.target or "", opt_str(step.scope) or ""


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
    """Keep only fingerprints of accessible labels and the row containing each control.

    A field outside any row counts as a row of its own.
    """

    def __init__(self, tree: list[Any]) -> None:
        self._rows: dict[str, tuple[int, ...]] = {}
        self._written: set[tuple[int, ...]] = set()
        labels: dict[str, int] = {}
        contents: dict[int, int] = {}
        remaining = 20000

        def visit(node: Any, rows: tuple[int, ...], depth: int) -> int:
            nonlocal remaining
            remaining -= 1
            if depth > 128 or remaining < 0:
                raise ValueError("Accessible tree too large to verify references. Narrow the page.")
            if isinstance(node, str):
                return hash(node)
            raw, role, position = node.get("ref", ""), node["role"], remaining
            label = hash((role, node.get("name"), node.get("text")))
            if role in ("row", "listitem") or role in FIELDS and not rows:
                rows = (*rows, position)
            chosen = (
                [o.get("name") for o in _options(node) if o.get("selected")] if role == "combobox" else []
            )
            parts = [visit(child, rows, depth + 1) for child in node.get("children", ())]
            content = hash((label, tuple(chosen), tuple(parts)))
            if role in ("row", "listitem"):
                contents[position] = content
            if raw:
                labels[raw], self._rows[raw] = label, rows
            return content

        for node in tree:
            visit(node, (), 0)
        self._known = {
            raw: (label, contents.get(self._rows[raw][-1], 0) if self._rows[raw] else 0)
            for raw, label in labels.items()
        }

    def __contains__(self, raw: str) -> bool:
        return raw in self._known

    def same(self, raw: str, live: "Identities") -> bool:
        return raw in self and live._known.get(raw) == self._known[raw]

    def check_entries(self, steps: list[MacroStep], listed: Container[str]) -> None:
        """Refuse a later action in a row that a fill or select may have re-sorted.

        Rows inside one another count as one. No page data proves that the row still holds the
        same record (test_a_row_re_sorted_by_its_own_entry_never_sends_another_record).
        """
        written = set(self._written)
        for step in steps:
            rows = {self._rows.get(split_ref(ref)[1], ()) for ref in _refs(step) if ref in listed} - {()}
            if step.op not in PASSIVE and any(a[-1] in b or b[-1] in a for a in rows for b in written):
                raise ValueError(
                    "An entry comes first in this field or row, which may then belong to another record. "
                    "Send one action per batch there, with a fresh Snapshot between them."
                )
            if step.op in ("fill", "select"):
                written |= rows

    async def enter(
        self, page: Page, raw: str, value: str, write: Callable[[], Awaitable[str | None]]
    ) -> None:
        """Write into one control, then let its row be read while it holds exactly that value."""
        tree: list[Any] = []
        row = self._rows[raw] if raw in self else ()
        added = bool(row and row not in self._written)
        if raw in self:
            if added:
                self._written.add(row)
            with suppress(Error):
                tree = await page.aria_snapshot_json(mode="ai")
        try:
            chosen = await write()
        except ValueError as exc:
            if added and getattr(exc, "failure", None) is AttemptFailure.PREFLIGHT:
                self._written.discard(row)
            raise
        with suppress(Error, ValueError):
            if tree:
                await self._expect(page, raw, " ".join((value if chosen is None else chosen).split()), tree)

    async def _expect(self, page: Page, raw: str, value: str, tree: list[Any]) -> None:
        before, now = Identities(tree), await page.aria_snapshot_json(mode="ai")
        *containers, control = _path(tree, raw)
        _enter(control, value)
        for was, seen in zip(containers, _path(now, raw), strict=False):
            if was["role"] not in ("row", "listitem"):
                was["name"] = seen.get("name")
        wanted, live = Identities(tree), Identities(now)
        for ref in self._known.keys() & wanted._known.keys():
            if self.same(ref, before) and wanted.same(ref, live):
                self._known[ref] = wanted._known[ref]
