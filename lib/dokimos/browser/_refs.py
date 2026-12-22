"""Compare accessible identities within a document."""

import re
from typing import Any

from dokimos.core.models import MacroStep, opt_str


def absence(step: MacroStep) -> bool:
    return step.op == "check" and bool(re.fullmatch(r"hidden|count=0+", opt_str(step.value) or ""))


def identities(tree: list[Any]) -> dict[str, int]:
    """Keep only fingerprints of accessible labels and the row containing each control."""
    controls = {}
    rows = {}
    remaining = 20000

    def visit(node: Any, row: str, depth: int) -> int:
        nonlocal remaining
        remaining -= 1
        if depth > 128 or remaining < 0:
            raise ValueError("Accessible tree too large to verify references. Narrow the page.")
        if isinstance(node, str):
            return hash(node)
        raw, role = node.get("ref", ""), node["role"]
        if role in ("row", "listitem"):
            row = raw
        label = hash((role, node.get("name"), node.get("text")))
        if raw:
            controls[raw] = label, row
        content = hash((label, tuple(visit(child, row, depth + 1) for child in node.get("children", ()))))
        if raw and raw == row:
            rows[row] = content
        return content

    for node in tree:
        visit(node, "", 0)
    return {raw: hash((label, rows.get(row))) for raw, (label, row) in controls.items()}
