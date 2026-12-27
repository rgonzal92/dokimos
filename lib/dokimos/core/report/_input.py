"""Name the records a caller may add to a Run Report, and the fields only Dokimos may fill."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import get_args, get_origin

import msgspec

from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig
from dokimos.core.records import SUPPLIED, Supplied, decode, field_types, load
from dokimos.core.report._checks import Checks
from dokimos.core.report._env import LIMIT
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

_RECORDS: dict[str, type[Input | Plan | Checks]] = {
    str(model.__struct_config__.tag): model for model in get_args(Input | Plan | Checks)
}
_LIVE_TICKET = "Dokimos reads the live ticket."
_SUPPLIED: Supplied = {
    Assessment: {"require_same_record": SUPPLIED},
    Batch: dict.fromkeys(
        ("batch", "build", "environment", "components", "grants", "revision_unconfigured"), SUPPLIED
    )
    | {"checks": "Use kind checks for independent grouped checks."},
    Confirmation: {"build": "Dokimos records the running build."},
    Decision: {"offset": "Dokimos records follow-up attempts."},
    Deployment: {"links": "Dokimos reads them from GitLab."},
    Rollout: dict.fromkeys(("environment", "build", "since", "at", "unrecorded"), SUPPLIED),
    RefreshJira: {"jira": _LIVE_TICKET},
    Start: dict.fromkeys(("started_ms", "scoped", "versions", "unrecorded"), SUPPLIED)
    | {
        "configured_revision": "Dokimos records the Workspace revision.",
        "jira": _LIVE_TICKET,
        "plan_link": "Dokimos links the run when starting a plan.",
    },
    Visit: {"generation": "Dokimos verifies the current map."},
}


def _children(annotation: object, suffix: str = "") -> Iterator[tuple[str, type[msgspec.Struct]]]:
    if isinstance(annotation, type) and issubclass(annotation, msgspec.Struct):
        yield suffix, annotation
    inner = "[]" if get_origin(annotation) in (list, tuple, dict) else suffix
    for part in get_args(annotation):
        yield from _children(part, inner)


def _names(model: type[msgspec.Struct], prefix: str) -> Iterator[str]:
    for name, kind in field_types(model).items():
        if prefix:
            yield f"{prefix}.{name}"
        for suffix, child in _children(kind):
            for start in {f"{prefix}.{name}" if prefix else name, name}:
                if suffix:
                    yield start + suffix
                yield from _names(child, start + suffix)


def _field_names() -> frozenset[str]:
    """Every `<record>.<field>` name in the report records and settings, with `[]` for list items."""
    records = {name for tag, model in _RECORDS.items() for name in _names(model, tag)}
    return frozenset(records.union(_names(WorkspaceConfig, "")))


REPORT_FIELDS = _field_names()


def _event(data: object) -> Input | Plan:
    if not isinstance(data, dict):
        raise SettingsError("Invalid --record. Use one JSON object with a kind field.")
    kind = data.get("kind")
    if not isinstance(kind, str) or kind not in _RECORDS:
        raise SettingsError("Invalid kind. Use one of " + ", ".join(_RECORDS) + ".")
    event = decode(data, _RECORDS[kind], _SUPPLIED, kind)
    return event.bind() if isinstance(event, Checks) else event


def decode_record(record: str) -> Input | Plan:
    return _event(load(record, LIMIT))


@contextmanager
def numbered(position: int) -> Iterator[None]:
    """Say which entry of a group was refused."""
    try:
        yield
    except SettingsError as exc:
        raise SettingsError(f"Entry {position}. {exc}") from None


def decode_group(record: str) -> list[Input]:
    data = load(record, LIMIT)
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
