"""Validation rules declared by JSX controls, form options and Zod fields."""

import re

from ast_grep_py import SgNode

from dokimos.codemap.ts import _behavior as behavior
from dokimos.codemap.ts import _controls, _guards
from dokimos.codemap.ts._modules import expression_value
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import ControlRules, Symbol
from dokimos.core.obligations import calendar_day, stated_limit
from dokimos.core.sanitize import NUMERIC_LITERAL, private

_REGISTER_RULES = {
    "required": "required",
    "minLength": "min",
    "maxLength": "max",
    "min": "min",
    "max": "max",
    "pattern": "regex",
}
_ZOD_RULES = {"min", "max", "regex", "required", "nonempty", "email", "positive", "int", "url"}


def _required(value: SgNode) -> str:
    """When the field is required. A message, `true` or a bare attribute means always."""
    always = value.kind() in {"string", "template_string", "true", "property_identifier"}
    return "" if always else "if " + " ".join(behavior.unwrap(value).text().split())


def _length(field: str, value: SgNode) -> str:
    text = value.text()
    if private(field) or private(text):
        return "?"
    if value.kind() != "string":
        return text
    literal = text[1:-1]
    return literal if re.fullmatch(r"[0-9]+", literal) else text


def _form_value(option: SgNode) -> SgNode | None:
    value = behavior.properties(option).get("value") if option.kind() == "object" else option
    return value if value and value.kind() not in {"false", "object"} else None


def pair_rules(owner: Symbol, field: str, value: SgNode) -> None:
    """Inspect direct form options or a Zod chain, leaving nested fields to their own pairs."""
    value = expression_value(value)
    if value.kind() == "object":
        for key, option in behavior.properties(value).items():
            if key in {"required", "min", "max", "pattern"} and (bound := _form_value(option)):
                owner.rules.append((field, _REGISTER_RULES[key], bound.text()))
        return
    _zod_rules(owner, field, value)


def _zod_rules(owner: Symbol, field: str, value: SgNode) -> None:
    """Walk back to the constructor. Bounds after a transformation can measure a different type."""
    rules = []
    implied = True
    after_transform = 0
    while value.kind() == "call_expression" and (fn := value.field("function")):
        receiver, method = fn.field("object"), fn.field("property")
        if not receiver or not method:
            return
        name = method.text()
        if name in _ZOD_RULES:
            arg = next((_guards.limit(a) or a.text() for a in arguments(value) if a.kind() != "comment"), "")
            rule = "required" if name == "nonempty" else name
            rules.append((field, rule, arg))
        if name in {"optional", "nullish", "default", "catch", "required", "nonempty"}:
            implied = False
        value = expression_value(receiver)
        if value.kind() in {"identifier", "member_expression"} and value.text() in {"z", "z.coerce"}:
            start = len(owner.rules)
            owner.rules.extend(reversed(rules))
            end = len(owner.rules) - after_transform
            if start < end:
                kind = name if name in {"number", "string"} else ""
                owner.control_rules.append(ControlRules(start, end, field_type=kind))
            if after_transform:
                owner.control_rules.append(ControlRules(end, len(owner.rules)))
            if implied:
                owner.rules.append((field, "required", ""))
            return
        if name in {"array", "pipe", "transform", "or", "and"}:
            after_transform = len(rules)


def register_rules(owner: Symbol, args: list[SgNode]) -> None:
    """Form-library rules such as `register("email", {required: true, maxLength: 80})`."""
    if len(args) < 2 or args[0].kind() != "string" or args[1].kind() != "object":
        return
    field = args[0].text()[1:-1]
    start = len(owner.rules)
    lengths: list[int] = []
    for key, option in behavior.properties(args[1]).items():
        if (rule := _REGISTER_RULES.get(key)) and (value := _form_value(option)):
            text = value.text()
            if rule == "required":
                text = _required(value)
            elif key in {"minLength", "maxLength"}:
                text = _length(field, value)
                lengths.append(len(owner.rules) - start)
            owner.rules.append((field, rule, text))
    if len(owner.rules) > start:
        owner.control_rules.append(ControlRules(start, len(owner.rules), tuple(lengths)))


def jsx_rules(owner: Symbol, node: SgNode, tag: str) -> None:
    if tag != "input" and not re.search(r"\b(?:required|minLength|maxLength)\b", node.text()):
        return
    props = behavior.properties(node)
    field = next((v.text()[1:-1] for k in ("name", "id") if (v := props.get(k)) and v.kind() == "string"), "")
    if not field:
        if tag != "input":
            return
        field = f"input:{node.range().start.line + 1}"
    input_type = props.get("type")
    date_input = (
        input_type is not None and input_type.kind() == "string" and input_type.text()[1:-1].lower() == "date"
    )
    start = len(owner.rules)
    lengths: list[int] = []
    for attr, value in props.items():
        if attr in {"required", "minLength", "maxLength"} and value.kind() != "false":
            text = _required(value) if attr == "required" else _length(field, value)
            if attr != "required":
                lengths.append(len(owner.rules) - start)
            owner.rules.append((field, _REGISTER_RULES[attr], text))
        elif tag == "input" and not private(field):
            if literal := _literal_bound(attr, value, date_input):
                owner.rules.append((field, attr, literal))
    if len(owner.rules) > start:
        form_id = _controls.form_id(node, props) if tag in {"input", "select", "textarea"} else ""
        owner.control_rules.append(ControlRules(start, len(owner.rules), tuple(lengths), form_id=form_id))


def _literal_bound(attr: str, value: SgNode, date_input: bool) -> str:
    string = value.kind() == "string"
    text = value.text()[1:-1] if string else value.text()
    if attr == "pattern":
        return text if string and not private(text) else ""
    if date_input and attr in {"min", "max"}:
        return text if string and calendar_day(text) else ""
    text = stated_limit(text) or text
    if attr == "type":
        return text if string and text in {"number", "email", "url"} else ""
    if attr == "step" and string and text == "any":
        return text
    if attr in {"min", "max", "step"} and NUMERIC_LITERAL.fullmatch(text):
        return text
    return ""
