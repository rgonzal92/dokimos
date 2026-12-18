"""Qualify short references and compare accessible identities within a document."""

import re
from typing import Any

import msgspec

from dokimos.core.models import Act, MacroStep, opt_str
from dokimos.core.sanitize import SHORT_REF

# A snapshot ID is "s" and the generation number, as captures write it.
_SNAPSHOT_ID = r"s\d+"
REF_TOKEN = re.compile(rf"(?:{_SNAPSHOT_ID}:)?(?:{SHORT_REF.pattern})")


def split(token: str) -> tuple[str, str]:
    """Split a full ref, cursor or scope into its snapshot ID and the part after the first colon."""
    generation, _, rest = token.partition(":")
    return generation, rest


def qualify_ref(token: str | None, snapshot_id: str | None) -> str | None:
    """Give a short ref its snapshot ID. Leave selectors, saved names and full refs as written."""
    if snapshot_id is not None and not re.fullmatch(_SNAPSHOT_ID, snapshot_id):
        raise ValueError("Copy snapshot_id from the first line of a snapshot, such as s12.")
    if token is None or not REF_TOKEN.fullmatch(token):
        return token
    if ":" not in token:
        if snapshot_id is None:
            raise ValueError("Add snapshot_id from the snapshot's first line to use short refs.")
        return f"{snapshot_id}:{token}"
    if snapshot_id not in (None, split(token)[0]):
        raise ValueError("Ref is from a different snapshot than snapshot_id. Use one snapshot per call.")
    return token


def qualify(cmd: Act) -> Act:
    """Give short refs in the steps the call's snapshot ID, which must then be the current snapshot."""
    for step in cmd.steps:
        name = step.save_as
        if isinstance(name, str) and (":" in name or SHORT_REF.fullmatch(name)):
            raise ValueError("Use an intent name without a colon or Snapshot Ref syntax.")
    steps = [
        msgspec.structs.replace(
            step,
            target=step.target if step.op in ("goto", "eval") else qualify_ref(step.target, cmd.snapshot_id),
            scope=qualify_ref(scope, cmd.snapshot_id) if isinstance(scope := step.scope, str) else scope,
        )
        for step in cmd.steps
    ]
    scope = qualify_ref(cmd.scope, cmd.snapshot_id)
    return msgspec.structs.replace(cmd, steps=steps, scope=scope)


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
