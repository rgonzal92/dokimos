"""Encode and replay canonical journal entries."""

from collections.abc import Sequence
from typing import BinaryIO

import msgspec
from msgspec.structs import replace

from dokimos.core import SettingsError
from dokimos.core.report._env import LIMIT
from dokimos.core.report._events import Event, Rollout, Start
from dokimos.core.report._validation import RunReducer
from dokimos.core.sanitize import mask


def _opening_group(events: Sequence[Event]) -> tuple[Start, Rollout] | None:
    match events:
        case [Start(versions=versions) as start, Rollout(reason="start") as deployment] if versions:
            return start, deployment
    return None


def _step(run: str, reducer: RunReducer, raw: bytes) -> None:
    """Saved text is masked when shown, so a mask that widens later does not lock an older journal."""
    try:
        _, saved = msgspec.json.decode(raw, type=tuple[str, Event | list[Event]])
        if raw != msgspec.json.encode((run, saved)) + b"\n" or saved == []:
            raise ValueError
        events = saved if isinstance(saved, list) else [saved]
        if (opening := _opening_group(events)) and not (opening[1].components or opening[1].unrecorded):
            start, deployment = opening
            events = [start, replace(deployment, components=start.versions, unrecorded=start.unrecorded)]
        for event in events:
            reducer.step(event)
    except ValueError:
        entry = len(reducer.state.events) + 1
        raise SettingsError(
            f"Invalid saved entry #{entry}. Keep the journal. Stop and never replay."
        ) from None


def replay(
    run: str, stream: BinaryIO, *, allow_empty: bool = False, write: bool = False
) -> tuple[RunReducer, bool]:
    """Read the valid entries. Only a reader may stop before an unfinished one, reported as true."""
    reducer = RunReducer()
    while raw := stream.readline(LIMIT + 2):
        if not write and reducer.state.events and not raw.endswith(b"\n") and len(raw) <= LIMIT:
            return reducer, True
        _step(run, reducer, raw)
    if not reducer.state.events and not allow_empty:
        raise SettingsError("Empty report journal. Verify the run ID. Never replay uncertain actions.")
    return reducer, False


def encode(run: str, first: Event, *rest: Event) -> bytes:
    """Entries recorded together share one line, so a torn write can never leave only some of them."""
    events = (first, *rest)
    grouped: Event | tuple[Event, ...] = events if rest else first
    if opening := _opening_group(events):
        start, deployment = opening
        if (deployment.components, deployment.unrecorded) == (start.versions, start.unrecorded):
            grouped = start, replace(deployment, components=(), unrecorded={})
    data = msgspec.json.encode((run, grouped))
    text = data.decode()
    if len(data) > LIMIT:
        raise SettingsError(f"Shorten the report record to fit {LIMIT} bytes including the run ID.")
    if mask(text) != text:
        private = (
            f"{event.__struct_config__.tag}.{field.name}"
            for event in events
            for field in msgspec.structs.fields(event)
            if mask(value := msgspec.json.encode(getattr(event, field.name)).decode()) != value
        )
        label = next(private, first.__struct_config__.tag)
        raise SettingsError(f"Remove sensitive text or control characters from {label}.")
    return data + b"\n"
