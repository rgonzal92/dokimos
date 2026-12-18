"""Validation rules declared by JSX controls and form registrations."""

import re

from ast_grep_py import SgNode

from dokimos.codemap.ts import _behavior as behavior
from dokimos.core.models import Symbol
from dokimos.core.sanitize import private

_REGISTER_RULES = {
    "required": "required",
    "minLength": "min",
    "maxLength": "max",
    "min": "min",
    "max": "max",
    "pattern": "regex",
}


def register_rules(owner: Symbol, args: list[SgNode]) -> None:
    """Form-library rules such as `register("email", {required: true, maxLength: 80})`."""
    if len(args) < 2 or args[0].kind() != "string" or args[1].kind() != "object":
        return
    for key, value in behavior.properties(args[1]).items():
        if rule := _REGISTER_RULES.get(key):
            value = behavior.properties(value).get("value", value) if value.kind() == "object" else value
            if value.text() != "false":
                owner.rules.append((args[0].text()[1:-1], rule, "" if rule == "required" else value.text()))


def jsx_rules(owner: Symbol, node: SgNode, tag: str) -> None:
    if tag != "input" and not re.search(r"\b(?:required|minLength|maxLength)\b", node.text()):
        return
    props = behavior.properties(node)
    field = next((v.text()[1:-1] for k in ("name", "id") if (v := props.get(k)) and v.kind() == "string"), "")
    if not field:
        if tag != "input":
            return
        field = f"input:{node.range().start.line + 1}"
    for attr, value in props.items():
        text = value.text()
        if attr in {"required", "minLength", "maxLength"} and text != "false":
            owner.rules.append((field, _REGISTER_RULES[attr], "" if attr == "required" else text))
        elif tag == "input" and not private(field):
            literal = text[1:-1] if value.kind() == "string" else text
            if _literal_bound(attr, literal, value.kind()):
                owner.rules.append((field, attr, literal))


def _literal_bound(attr: str, text: str, kind: str) -> bool:
    if attr == "type":
        return kind == "string" and text in {"number", "email", "url"}
    if attr == "pattern":
        return kind == "string" and bool(text) and not private(text)
    if attr == "step" and kind == "string" and text == "any":
        return True
    return attr in {"min", "max", "step"} and bool(re.fullmatch(r"-?(?:\d+|\d*\.\d+)(?:[eE]-?\d+)?", text))
