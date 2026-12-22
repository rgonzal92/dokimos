"""Compare accessible identities within a document."""

import re
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Error, Locator, Page

from dokimos.core.models import MacroStep, opt_str, split_ref


def absence(step: MacroStep) -> bool:
    return step.op == "check" and bool(re.fullmatch(r"hidden|count=0+", opt_str(step.value) or ""))


FIELDS = frozenset({"textbox", "searchbox", "combobox", "spinbutton"})


@dataclass
class _Row:
    """Fingerprints of one row, or of one field outside any row.

    An entry in `values` belongs to the fields named in its key. A container's
    accessible name can repeat their values, so it is kept there too.
    """

    content: int = 0
    values: dict[tuple[str, ...], int] = field(default_factory=dict)


def listed(labels: dict[str, str], name: str) -> str:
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


class Identities:
    """Keep only fingerprints of accessible labels and the row containing each control."""

    def __init__(self, tree: list[Any]) -> None:
        self._controls: dict[str, tuple[int, _Row]] = {}
        self._written: set[str] = set()
        self._remaining = 20000
        for node in tree:
            self._visit(node, (), 0)

    def _visit(self, node: Any, rows: tuple[_Row, ...], depth: int) -> tuple[int, tuple[str, ...]]:
        """Return the node's fingerprint without field values, and the refs of the fields inside it."""
        self._remaining -= 1
        if depth > 128 or self._remaining < 0:
            raise ValueError("Accessible tree too large to verify references. Narrow the page.")
        if isinstance(node, str):
            return hash(node), ()
        raw, role, name, text = node.get("ref", ""), node["role"], node.get("name"), node.get("text")
        own = _Row()
        if role in ("row", "listitem"):
            rows = (*rows, own)
        children = node.get("children", ())
        inside = [self._visit(child, rows, depth + 1) for child in children]
        held = tuple(ref for _, refs in inside for ref in refs)
        entry = bool(raw) and role in FIELDS
        if entry:
            held = (raw, *held)
            chosen = [c.get("name") for c in children if rows and isinstance(c, dict) and c.get("selected")]
            value = hash((text, *chosen))
            for row in rows or (own,):
                row.values[held] = value
        elif held:
            for row in rows:
                row.values[held] = hash((row.values.get(held), name))
        label = hash((role, name, None if entry else text))
        content = hash((role if held and not entry else label, tuple(part for part, _ in inside)))
        if rows and rows[-1] is own:
            own.content = content
        if raw:
            self._controls[raw] = label, rows[-1] if rows else own
        return content, held

    def get(self, raw: str) -> tuple[int, ...] | None:
        if raw not in self._controls:
            return None
        label, row = self._controls[raw]
        return label, row.content, *row.values.values()

    async def accept(self, page: Page, target: Locator) -> None:
        """Expect the values Dokimos has just entered. Any other change still makes a Ref stale."""
        with suppress(Error, KeyError, TypeError, ValueError):
            (node,) = await target.aria_snapshot_json(mode="ai", timeout=500)
            self._written.add(node["ref"])
            live = Identities(await page.aria_snapshot_json(mode="ai"))._controls
            for raw in self._controls.keys() & live.keys():
                known, seen = self._controls[raw][1].values, live[raw][1].values
                for held in known.keys() & seen.keys():
                    if self._written.intersection(held):
                        known[held] = seen[held]
