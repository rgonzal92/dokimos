"""Explain invalid report input using schema names, never arbitrary keys or values."""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from types import NoneType, UnionType
from typing import Literal, TypeAliasType, Union, get_args, get_origin

import msgspec

from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig
from dokimos.core.report._checks import Checks
from dokimos.core.report._env import BATCH_SUPPLIED, LIMIT, printable
from dokimos.core.report._events import (
    Assessment,
    Batch,
    Confirmation,
    Decision,
    Deployment,
    Input,
    RefreshJira,
    Rollout,
    Start,
    Visit,
)
from dokimos.core.report._plan import Plan

_RECORDS = {model.__struct_config__.tag: model for model in get_args(Input | Plan | Checks)}
_SUPPLIED: dict[object, tuple[str, ...]] = {
    Assessment: ("require_same_record",),
    Batch: (*BATCH_SUPPLIED, "checks"),
    Confirmation: ("build",),
    Decision: ("offset",),
    Deployment: ("links",),
    Rollout: ("environment", "build", "since", "at", "unrecorded"),
    RefreshJira: ("jira",),
    Start: ("jira", "started_ms", "scoped", "versions", "unrecorded", "plan_link"),
    Visit: ("generation",),
}


def fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for i, (key, value) in enumerate(pairs, 1):
        if key in result:
            raise SettingsError(f"Duplicate JSON field #{i} in its object. Supply each field once.")
        if not printable(key):
            raise SettingsError(f"Invalid JSON field #{i} in its object. Use a printable field name.")
        result[key] = value
    return result


def _choices(annotation: object) -> list[str]:
    parts = get_args(annotation) if get_origin(annotation) in (Union, UnionType) else (annotation,)
    return [str(v) for part in parts if get_origin(part) is Literal for v in get_args(part) if v]


def _expected(annotation: object) -> str:
    if isinstance(annotation, TypeAliasType):
        annotation = annotation.__value__
    origin = get_origin(annotation)
    if choices := _choices(annotation):
        return "one of " + ", ".join(choices)
    if origin in (list, tuple):
        size = len(get_args(annotation))
        if origin is tuple and Ellipsis not in get_args(annotation):
            return f"an array of length {size}"
        return "an array"
    names: dict[object, str] = {int: "an integer", str: "a string", bool: "true or false"}
    return names.get(annotation, "an object")


def expected_value(model: object, path: str) -> str:
    """Say what belongs at the position of a msgspec error, without repeating the input."""
    return _expected(_location(model, None, path)[1])


def _field(model: object, name: str) -> object:
    if isinstance(model, type) and issubclass(model, msgspec.Struct):
        for field in _fields(model):
            if field.name == name:
                optional = NoneType in get_args(field.type)
                return get_args(field.type)[0] if optional else field.type
    return None


def _children(annotation: object, suffix: str = "") -> Iterator[tuple[str, type[msgspec.Struct]]]:
    if isinstance(annotation, type) and issubclass(annotation, msgspec.Struct):
        yield suffix, annotation
    inner = "[]" if get_origin(annotation) in (list, tuple, dict) else suffix
    for part in get_args(annotation):
        yield from _children(part, inner)


_fields = cache(msgspec.structs.fields)


def _names(model: type[msgspec.Struct], prefix: str) -> Iterator[str]:
    for field in _fields(model):
        if prefix:
            yield f"{prefix}.{field.name}"
        for suffix, child in _children(field.type):
            for start in {f"{prefix}.{field.name}" if prefix else field.name, field.name}:
                if suffix:
                    yield start + suffix
                yield from _names(child, start + suffix)


def _field_names() -> frozenset[str]:
    """Every `<record>.<field>` name in the report records and settings, with `[]` for list items."""
    records = {name for tag, model in _RECORDS.items() for name in _names(model, str(tag))}
    return frozenset(records.union(_names(WorkspaceConfig, "")))


REPORT_FIELDS = _field_names()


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
            model = get_args(model)[0]
            data = data[index] if isinstance(data, list) else None
        else:
            break
        label += part
    return label, model, data


def _unknown(label: str, model: object, obj: object, *, root: bool) -> SettingsError:
    """Give the unknown field's position and the fields a caller may supply. Never repeat its name."""
    names = ["kind"] if root else []
    if isinstance(model, type) and issubclass(model, msgspec.Struct):
        names += [f.name for f in _fields(model) if f.name not in _SUPPLIED.get(model, ())]
    use = f"Use only {', '.join(names) or 'documented fields'}."
    if isinstance(obj, dict):
        for index, key in enumerate(obj, 1):
            if (not root or key != "kind") and _field(model, key) is None:
                return SettingsError(f"Remove unknown field #{index} from {label}. {use}")
    return SettingsError(f"Remove the unknown field from {label}. {use}")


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
        return _unknown(label, model, obj, root=not suffix)
    missing = re.fullmatch(r"Object missing required field `(\w+)`", message)
    if missing and (field := _field(model, missing[1])) is not None:
        return SettingsError(f"{label}.{missing[1]} is required. Supply {_expected(field)}.")
    return SettingsError(f"Invalid {label}. Supply {_expected(model)}.")


def _load(record: str) -> object:
    if len(record.encode()) > LIMIT:
        raise SettingsError(f"Shorten --record to at most {LIMIT} bytes.")
    try:
        return json.loads(record, object_pairs_hook=fields)
    except json.JSONDecodeError as exc:
        raise SettingsError(
            f"Invalid --record JSON at line {exc.lineno}, column {exc.colno}. Supply one JSON object."
        ) from None


def _event(data: object) -> Input | Plan:
    try:
        event: Input | Plan | Checks = msgspec.convert(data, type=Input | Plan | Checks)
    except msgspec.ValidationError as exc:
        raise _invalid(data, exc) from None
    if isinstance(event, Start) and event.plan_link:
        raise SettingsError("Omit start.plan_link. Dokimos links the run when starting a plan.")
    if isinstance(event, Checks):
        return event.bind()
    if isinstance(event, Batch) and event.checks:
        raise SettingsError("Omit batch.checks. Use kind checks for independent grouped checks.")
    if isinstance(event, Decision) and event.offset:
        raise SettingsError("Omit decision.offset. Dokimos records follow-up attempts.")
    return event


def decode_record(record: str) -> Input | Plan:
    return _event(_load(record))


@contextmanager
def numbered(position: int) -> Iterator[None]:
    """Say which entry of a group was refused."""
    try:
        yield
    except SettingsError as exc:
        raise SettingsError(f"Entry {position}. {exc}") from None


def decode_group(record: str) -> list[Input]:
    data = _load(record)
    if not isinstance(data, list):
        raise SettingsError("Invalid --record. Use one JSON array of records.")
    events: list[Input] = []
    for position, item in enumerate(data, 1):
        with numbered(position):
            event = _event(item)
            if isinstance(event, Plan):
                raise SettingsError("Preview a plan alone.")
            events.append(event)
    return events
