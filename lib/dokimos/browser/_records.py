"""Read which controls on a page could belong to several records."""

from collections import Counter
from typing import Any, NamedTuple

from dokimos.browser._refs import FIELDS, MOVED, RECORDS

MISSING = (
    "A step after an entry names a control that the page does not show yet. End the batch at the step that "
    "shows it, with snapshot=true. Then act from that fresh Snapshot."
)
_CONTROLS = FIELDS | set(
    "button link tab option menuitem menuitemcheckbox menuitemradio checkbox radio switch slider".split()
)


class Label(NamedTuple):
    role: str
    name: str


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


def _group(node: dict[str, Any]) -> bool:
    if node["role"] == "article":
        return True
    if node["role"] not in ("generic", "group", "region"):
        return False
    roles = {child["role"] for child in node.get("children", ()) if isinstance(child, dict)}
    return "heading" in roles or bool(roles & FIELDS and "button" in roles)


def _siblings(
    children: list[Any], inside: bool = False, owner: int = 0
) -> list[tuple[dict[str, Any], bool, int]]:
    """Keep the enclosing card and heading even when only one record is currently visible."""
    nodes = [child for child in children if isinstance(child, dict)]
    groups = {id(node) for node in nodes if not inside and _group(node)}
    found = []
    for node in nodes:
        role = node["role"]
        group = id(node) in groups
        shared = inside or role in RECORDS or (group and len(groups) > 1)
        if role == "heading":
            owner = hash((owner, node.get("name")))
        context = hash((owner, node.get("ref"), node.get("name"))) if role == "article" else owner
        found.append((node, shared, context))
    return found


class Records:
    """Remember every control that could belong to several records, until a Snapshot."""

    def __init__(self) -> None:
        self.controls: dict[str, Label | None] = {}
        self.refs: dict[Label | None, str] = {}
        self._shared: set[Label | None] = {None}
        self._owners: dict[Label | None, int] = {}

    def note(self, tree: list[Any]) -> None:
        self.controls, self.refs = {}, {}
        found = list[tuple[tuple[Label | None, ...], bool]]()
        nodes = _siblings(tree)
        while nodes:
            node, inside, owner = nodes.pop()
            ref: str = node.get("ref", "")
            if node["role"] in _CONTROLS:
                names = labels(node)
                self.controls[ref] = names[0]
                self.refs.update(dict.fromkeys(names, ref))
                moved = any(self._owners.setdefault(name, owner) != owner for name in names)
                found.append((names, inside or moved))
            nodes += _siblings(node.get("children", []), inside, owner)
        times = Counter(name for names, _ in found for name in names)
        for names, inside in found:
            if inside or any(times[name] > 1 for name in names):
                self._shared.update(names)

    def require(self, wanted: Label | None, *, repeated: bool = False) -> None:
        """Refuse a control that has no name, repeats, sits in a record or is not on the page."""
        detail = repeated and wanted and wanted.role in FIELDS and wanted.role != "searchbox"
        if wanted in self._shared or detail and self._owners.get(wanted):
            raise ValueError(MOVED)
        if wanted and wanted not in self.refs:
            raise ValueError(MISSING)
