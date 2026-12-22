"""Explain invalid report input using schema names, never arbitrary keys or values."""

import json
import re
from collections.abc import Iterator
from types import UnionType
from typing import Literal, get_args, get_origin

import msgspec

from dokimos.core import SettingsError
from dokimos.core._checks import Checks
from dokimos.core._plan import Plan
from dokimos.core._render import LIMIT
from dokimos.core.config import WorkspaceConfig
from dokimos.core.run_events import ID, Batch, Decision, Input

_RECORDS = {model.__struct_config__.tag: model for model in get_args(Input | Plan | Checks)}


def unique(items: list[str], field: str) -> set[str]:
    if len(set(items)) != len(items) or any(not s.strip() or not s.isprintable() for s in items):
        raise SettingsError(f"Use distinct, nonblank, printable entries in {field}.")
    return set(items)


def check_id(value: str, field: str) -> None:
    if not ID.fullmatch(value):
        raise SettingsError(
            f"Invalid {field}. Start with a letter or digit. "
            "Use 1–64 ASCII letters, digits, dots, underscores or hyphens."
        )


def fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for i, (key, value) in enumerate(pairs, 1):
        if key in result:
            raise SettingsError(f"Duplicate JSON field #{i} in its object. Supply each field once.")
        if not key.strip() or not key.isprintable():
            raise SettingsError(f"Invalid JSON field #{i} in its object. Use a printable field name.")
        result[key] = value
    return result


def _expected(annotation: object) -> str:
    if get_origin(annotation) is Literal:
        return "one of " + ", ".join(str(v) for v in get_args(annotation) if v)
    if get_origin(annotation) in (list, tuple):
        size = len(get_args(annotation))
        if get_origin(annotation) is tuple and Ellipsis not in get_args(annotation):
            return f"an array of length {size}"
        return "an array"
    names: dict[object, str] = {int: "an integer", str: "a string", bool: "true or false"}
    return names.get(annotation, "an object")


def _field(model: object, name: str) -> object:
    if isinstance(model, type) and issubclass(model, msgspec.Struct):
        for field in msgspec.structs.fields(model):
            if field.name == name:
                return get_args(field.type)[0] if get_origin(field.type) is UnionType else field.type
    return None


def _children(annotation: object, suffix: str = "") -> Iterator[tuple[str, type[msgspec.Struct]]]:
    if isinstance(annotation, type) and issubclass(annotation, msgspec.Struct):
        yield suffix, annotation
    inner = "[]" if get_origin(annotation) in (list, tuple, dict) else suffix
    for part in get_args(annotation):
        yield from _children(part, inner)


def _names(model: type[msgspec.Struct], prefix: str) -> Iterator[str]:
    for field in msgspec.structs.fields(model):
        if prefix:
            yield f"{prefix}.{field.name}"
        for suffix, child in _children(field.type):
            for start in {f"{prefix}.{field.name}" if prefix else field.name, field.name}:
                yield from _names(child, start + suffix)


def field_names() -> frozenset[str]:
    """Every `<record>.<field>` name in the report records and settings, with `[]` for list items."""
    records = {name for tag, model in _RECORDS.items() for name in _names(model, str(tag))}
    return frozenset(records.union(_names(WorkspaceConfig, "")))


def _location(model: object, data: object, path: str) -> tuple[str, object, object]:
    label = ""
    for part in re.findall(r"\.\w+|\[[0-9]{1,5}\]|\[\.\.\.\]", path):
        if part.startswith("."):
            model = _field(model, part[1:])
            if model is None:
                break
            data = data.get(part[1:]) if isinstance(data, dict) else None
        elif part == "[...]" and get_origin(model) is dict:
            model = get_args(model)[1]
            data = None
        elif get_origin(model) in (list, tuple) and part != "[...]":
            index = int(part[1:-1])
            if not isinstance(data, list) or index >= len(data):
                break
            model = get_args(model)[0]
            data = data[index]
        else:
            break
        label += part
    return label, model, data


def _invalid(data: object, error: msgspec.ValidationError) -> SettingsError:
    if isinstance(error.__cause__, SettingsError):
        return error.__cause__
    if not isinstance(data, dict):
        return SettingsError("Invalid --record. Use one JSON object with a kind field.")
    kind = data.get("kind")
    if not isinstance(kind, str) or kind not in _RECORDS:
        return SettingsError("Invalid kind. Use one of " + ", ".join(_RECORDS) + ".")
    message, sep, path = str(error).rpartition(" - at `$")
    if not sep:
        message, path = path, ""
    suffix, model, obj = _location(_RECORDS[kind], data, path)
    label = kind + suffix
    if message.startswith("Object contains unknown field"):
        if isinstance(obj, dict):
            for index, key in enumerate(obj, 1):
                if (suffix or key != "kind") and _field(model, key) is None:
                    return SettingsError(f"Remove unknown field #{index} from {label}. Use the report guide.")
        return SettingsError(f"Remove the unknown field from {label}. Use only documented fields.")
    missing = re.fullmatch(r"Object missing required field `(\w+)`", message)
    if missing and (field := _field(model, missing[1])) is not None:
        return SettingsError(f"{label}.{missing[1]} is required. Supply {_expected(field)}.")
    return SettingsError(f"Invalid {label}. Supply {_expected(model)}.")


def decode_record(record: str) -> Input | Plan:
    if len(record.encode()) > LIMIT:
        raise SettingsError(f"Shorten --record to at most {LIMIT} bytes.")
    try:
        data = json.loads(record, object_pairs_hook=fields)
        event: Input | Plan | Checks = msgspec.convert(data, type=Input | Plan | Checks)
    except json.JSONDecodeError as exc:
        raise SettingsError(
            f"Invalid --record JSON at line {exc.lineno}, column {exc.colno}. Supply one JSON object."
        ) from None
    except msgspec.ValidationError as exc:
        raise _invalid(data, exc) from None
    if isinstance(event, Checks):
        return event.bind()
    if isinstance(event, Batch) and event.checks:
        raise SettingsError("Omit batch.checks. Use kind checks for independent grouped checks.")
    if isinstance(event, Decision) and event.offset:
        raise SettingsError("Omit decision.offset. Dokimos records follow-up attempts.")
    return event
