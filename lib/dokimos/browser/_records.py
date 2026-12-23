"""Decide which controls are safe to change after an entry may have moved the page's records."""

import re
from collections import Counter, deque
from typing import Any, NamedTuple

from playwright.async_api import ElementHandle

from dokimos.browser._refs import FIELDS, RECORDS
from dokimos.core.models import MacroStep, opt_str, split_ref

MOVED = (
    "An earlier entry may have moved the records, so this action could reach another one. Take a fresh "
    "Snapshot first, even after a goto. Until then use only a Ref or role selector for a control that the "
    "page names once, outside any row or list item."
)
MISSING = (
    "A step after an entry names a control that the page does not show yet. End the batch at the step that "
    "shows it, with snapshot=true. Then act from that fresh Snapshot."
)
ELSEWHERE = (
    "The field of the last entry no longer has the focus. Take a fresh Snapshot, then give this key a target."
)
ALONE = (
    "The page may move the focus before this key. Give the key a target, or end the batch before the key "
    "with snapshot=true and use a Ref from that Snapshot."
)
_CONTROLS = FIELDS | set(
    "button link tab option menuitem menuitemcheckbox menuitemradio checkbox radio switch slider".split()
)


class Label(NamedTuple):
    role: str
    name: str


class Plan(NamedTuple):
    label: Label | None = None
    field: MacroStep | None = None
    ref: str = ""
    element: ElementHandle | None = None


def _scripted(step: MacroStep) -> bool:
    """A script given one element can change it. One without a parameter never receives the element."""
    script = opt_str(step.value) or step.target or ""
    given = "e" in split_ref(opt_str(step.scope) or "")[1] and not re.match(
        r"(async\s*)?\(\s*\)", script.strip()
    )
    return step.op == "eval" and given


def changes(step: MacroStep) -> bool:
    return step.op in ("click", "press", "hover", "fill", "select") or _scripted(step)


def enters(step: MacroStep) -> bool:
    if step.op == "press":
        return step.value != "Escape"
    return step.op in ("fill", "select") or _scripted(step)


def control(role: str, name: str) -> Label | None:
    words = " ".join(name.split())
    return Label(role, words) if words and role in _CONTROLS else None


def _text(node: Any, between: str) -> str:
    if isinstance(node, str):
        return node
    parts = (_text(child, between) for child in node.get("children", ()))
    return node.get("name") or node.get("text") or between.join(parts)


def labels(node: dict[str, Any]) -> tuple[Label | None, ...]:
    """Playwright leaves out a name that the control's own content repeats. A field holds a value there.

    The content does not say whether its parts touch, so it stands for both names.
    """
    role, name = node["role"], node.get("name", "")
    names = (name,) if name or role in FIELDS else (_text(node, " "), _text(node, ""))
    return tuple(dict.fromkeys(control(role, name) for name in names))


class Records:
    """Remember an entry, and every control that could belong to several records, until a Snapshot."""

    def __init__(self, tree: list[Any]) -> None:
        self.entered = False
        self.controls: dict[str, Label | None] = {}
        self.refs: dict[Label | None, str] = {}
        self.tree: list[Any] = []
        self._plans = deque[Plan]()
        self._shared: set[Label | None] = {None}
        self.note(tree)

    def expect(self, plans: list[Plan]) -> None:
        self._plans = deque(plans)

    def next(self) -> Plan:
        return self._plans.popleft() if self._plans else Plan()

    def guards(self, step: MacroStep) -> bool:
        return self.entered and changes(step)

    def note(self, tree: list[Any]) -> list[Any]:
        self.tree, self.controls, self.refs = tree, {}, {}
        found = list[tuple[tuple[Label | None, ...], bool]]()
        nodes = [(node, False) for node in tree]
        while nodes:
            node, inside = nodes.pop()
            if isinstance(node, str):
                continue
            inside, ref = inside or node["role"] in RECORDS, node.get("ref", "")
            if node["role"] in _CONTROLS:
                names = labels(node)
                self.controls[ref] = names[0]
                self.refs.update(dict.fromkeys(names, ref))
                found.append((names, inside))
            nodes += [(child, inside) for child in node.get("children", ())]
        times = Counter(name for names, _ in found for name in names)
        for names, inside in found:
            if inside or any(times[name] > 1 for name in names):
                self._shared.update(names)
        return tree

    def shows(self, wanted: Label) -> bool:
        return wanted in self.refs

    def require(self, wanted: Label | None) -> None:
        """Refuse a control that has no name, repeats, sits in a record or is not on the page."""
        if wanted in self._shared:
            raise ValueError(MOVED)
        if wanted and not self.shows(wanted):
            raise ValueError(MISSING)
