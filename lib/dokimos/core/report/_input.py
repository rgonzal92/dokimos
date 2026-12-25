"""Explain invalid report input using schema names, never arbitrary keys or values."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import get_args, get_origin

import msgspec

from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig
from dokimos.core.record_errors import details, expected, field_type, schema_fields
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


def _children(annotation: object, suffix: str = "") -> Iterator[tuple[str, type[msgspec.Struct]]]:
    if isinstance(annotation, type) and issubclass(annotation, msgspec.Struct):
        yield suffix, annotation
    inner = "[]" if get_origin(annotation) in (list, tuple, dict) else suffix
    for part in get_args(annotation):
        yield from _children(part, inner)


def _names(model: type[msgspec.Struct], prefix: str) -> Iterator[str]:
    for field in schema_fields(model):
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


def _unknown(label: str, model: object, obj: object, *, root: bool) -> SettingsError:
    """Give the unknown field's position and the fields a caller may supply. Never repeat its name."""
    names = ["kind"] if root else []
    if isinstance(model, type) and issubclass(model, msgspec.Struct):
        names += [f.name for f in schema_fields(model) if f.name not in _SUPPLIED.get(model, ())]
    use = f"Use only {', '.join(names) or 'documented fields'}."
    if isinstance(obj, dict):
        for index, key in enumerate(obj, 1):
            if (not root or key != "kind") and field_type(model, key) is None:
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
    suffix, model, obj, unknown, missing = details(error, _RECORDS[kind], data)
    label = kind + suffix
    if unknown:
        return _unknown(label, model, obj, root=not suffix)
    if missing and (field := field_type(model, missing)) is not None:
        return SettingsError(f"{label}.{missing} is required. Supply {expected(field)}.")
    return SettingsError(f"Invalid {label}. Supply {expected(model)}.")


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
