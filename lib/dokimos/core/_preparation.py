"""Bind every preparation effect to its own approval in this run."""

from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path

import msgspec

from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.files import read_allowlist
from dokimos.core.run_events import UNKNOWN_REVISIONS, Batch, Began, Decision, Event, Live, Observation


def _digest(batch: Batch, live: Live, effect: str, cfg: WorkspaceConfig) -> str:
    context = (
        str(Path.cwd()),
        batch.batch.split(".", 2)[2],
        batch.case,
        batch.build,
        batch.revision,
        cfg.app.base_url,
        (batch.snapshot_id, batch.frame, batch.row) if cfg.browser.shared else None,
        live,
        effect,
    )
    return sha256(msgspec.json.encode(context)).hexdigest()


def authorize(batch: Batch, live: Live) -> dict[str, str]:
    change = live.prepare
    if not change or batch.record != change.record or batch.revision.lower() in UNKNOWN_REVISIONS:
        raise ValueError
    cfg = load_config()
    standing = cfg.standing_approval
    routine: tuple[str, ...] = ()
    if (
        standing
        and not cfg.browser.shared
        and not change.restore
        and standing.agency == live.agency[1]
        and (not standing.role or standing.role == live.role[1])
    ):
        routine = standing.allow
    required: dict[str, str] = {}
    for effect in change.effects:
        digest = _digest(batch, live, effect, cfg)
        required[effect] = f"standing {digest}" if effect in routine else digest
    if set(change.effects) - set(routine):
        try:
            personal = read_allowlist("effects.allow")
        except FileNotFoundError:
            personal = set()
        missing = [f"{e} {key}" for e, key in required.items() if e not in routine and key not in personal]
        if missing:
            raise SettingsError("Personal approval required in effects.allow for " + ", ".join(missing))
    if batch.grants and batch.grants != required:
        raise SettingsError("Preparation approval changed. Stop before acting.")
    return required


def _changes(events: list[Event]) -> Iterator[tuple[Batch, Live, bool]]:
    seen = {e.began.binding.batch: e for e in events if isinstance(e, Observation)}
    live = None
    for e in events:
        if isinstance(e, Decision):
            live = e.live
        elif isinstance(e, Began) and live and live.prepare:
            result = seen.get(e.binding.batch)
            if not result or result.error not in ("prerequisite", "safety") or result.completed:
                verified = result and result.live_checked and not result.error and result.completed == 1
                yield e.binding, live, bool(verified)


def _restore(original: Batch, before: Live, batch: Batch, live: Live) -> bool:
    previous, change = before.prepare, live.prepare
    if not previous or not change or not before.state or not live.state:
        return False
    effect = previous.effects[0]
    return (
        previous.cleanup == "restore"
        and not previous.restore
        and change.cleanup == "none"
        and change.restore == original.batch
        and (batch.case, batch.revision, batch.build) == (original.case, original.revision, original.build)
        and (change.record, change.designation) == (previous.record, previous.designation)
        and change.after == before.state[1]
        and live == msgspec.structs.replace(before, state=(before.state[0], previous.after), prepare=change)
        and original.grants.get(effect, "").endswith(_digest(original, before, effect, load_config()))
    )


def check_history(events: list[Event], batch: Batch, live: Live) -> None:
    matched = False
    for prior, before, verified in _changes(events):
        same = (
            live.identity
            and before.identity
            and (live.agency[1], live.identity[1]) == (before.agency[1], before.identity[1])
        )
        if prior.record != batch.record and not same:
            continue
        if not verified:
            raise SettingsError("Uncertain preparation. Never replay.")
        if live.prepare:
            if not _restore(prior, before, batch, live):
                raise SettingsError("Never repeat preparation or overwrite another change.")
            matched = True
    if live.prepare and live.prepare.restore and not matched:
        raise SettingsError("No matching preparation to restore.")


def cleanup(events: list[Event]) -> list[str]:
    work = {}
    for batch, live, verified in _changes(events):
        change = live.prepare
        if not change:
            continue
        if change.restore and verified:
            status = "Verified cleanup"
        elif not verified or change.cleanup != "none":
            status = "Outstanding cleanup"
        else:
            status = "Verified preparation"
        work[batch.record] = f"{status} for {batch.record} · {batch.batch}"
    return list(work.values())
