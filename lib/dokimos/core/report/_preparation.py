"""Bind every preparation effect to its own approval in this run."""

import re
from collections.abc import Iterable, Iterator, Sequence
from hashlib import sha256

import msgspec

from dokimos.core import SettingsError
from dokimos.core.report._env import ReportEnv, run_of
from dokimos.core.report._events import (
    UNKNOWN_REVISIONS,
    Batch,
    Began,
    Case,
    Decision,
    Event,
    Live,
    Observation,
    Start,
)


def _digest(batch: Batch, live: Live, effect: str, env: ReportEnv) -> str:
    cfg = env.settings()
    context = (
        str(env.workspace.resolve()),
        run_of(batch.batch),
        batch.case,
        batch.build,
        batch.revision,
        cfg.app.base_url,
        (batch.snapshot_id, batch.frame, batch.row) if cfg.browser.shared else None,
        live,
        effect,
    )
    return sha256(msgspec.json.encode(context)).hexdigest()


def _standing_restore(events: Sequence[Event], batch: Batch, live: Live, env: ReportEnv) -> bool:
    change = live.prepare
    if not change or not change.restore or change.shared:
        return False
    return any(
        verified
        and _restore(prior, before, batch, live, env)
        and prior.grants
        and all(grant.startswith("standing ") for grant in prior.grants.values())
        for prior, before, verified in changes(events)
    )


def authorize(batch: Batch, live: Live, env: ReportEnv, events: Sequence[Event] = ()) -> dict[str, str]:
    change = live.prepare
    if not change or batch.record != change.record or batch.revision.lower() in UNKNOWN_REVISIONS:
        raise SettingsError(
            "Match batch.record to the approved preparation and provide a known batch.revision."
        )
    cfg = env.settings()
    if re.search(r"prod(?:uction)?(?:[^a-z]|$)", cfg.app.base_url, re.I):
        raise SettingsError("Only staging changes are allowed.")
    standing = cfg.standing_approval
    routine: tuple[str, ...] = ()
    if (
        standing
        and not cfg.browser.shared
        and not change.shared
        and (not change.restore or _standing_restore(events, batch, live, env))
        and standing.agency == live.agency[1]
        and (not standing.role or standing.role == live.role[1])
    ):
        routine = standing.allow
    required: dict[str, str] = {}
    for effect in change.effects:
        digest = _digest(batch, live, effect, env)
        required[effect] = f"standing {digest}" if effect in routine else digest
    if set(change.effects) - set(routine):
        try:
            personal = env.effects()
        except FileNotFoundError:
            personal = set()
        missing = [f"{e} {key}" for e, key in required.items() if e not in routine and key not in personal]
        if missing:
            raise SettingsError("Personal approval required in effects.allow for " + ", ".join(missing))
    if batch.grants and batch.grants != required:
        raise SettingsError("Preparation approval changed. Stop before acting.")
    return required


type Change = tuple[Batch, Live, bool]


def changes(events: Sequence[Event]) -> Iterator[Change]:
    seen = {e.began.binding.batch: e for e in events if isinstance(e, Observation)}
    live = None
    for e in events:
        if isinstance(e, Decision):
            live = e.live
        elif isinstance(e, Began) and live and live.prepare:
            result = seen.get(e.binding.batch)
            if (
                live.prepare.shared
                or not result
                or result.error not in ("preflight", "prerequisite", "safety")
                or result.completed
            ):
                verified = (
                    result
                    and result.live_checked
                    and not result.error
                    and result.completed == 1
                    and (not live.prepare.shared or result.setting_result == live.row(result=True))
                )
                yield e.binding, live, bool(verified)


def _same_target(original: Batch, before: Live, env: ReportEnv) -> bool:
    if not before.prepare:
        return False
    effect = before.prepare.effects[0]
    return original.grants.get(effect, "").endswith(_digest(original, before, effect, env))


def _restore(original: Batch, before: Live, batch: Batch, live: Live, env: ReportEnv) -> bool:
    previous, change = before.prepare, live.prepare
    if not previous or not change or not before.state or not live.state:
        return False
    if previous.shared or change.shared:
        if not previous.shared or not change.shared:
            return False
        if previous.shared.result() != (change.shared.version, change.shared.receipt):
            return False
    return (
        previous.cleanup == "restore"
        and not previous.restore
        and change.cleanup == "none"
        and change.restore == original.batch
        and (batch.case, batch.revision, batch.build) == (original.case, original.revision, original.build)
        and (change.record, change.designation) == (previous.record, previous.designation)
        and change.after == before.state[1]
        and live == msgspec.structs.replace(before, state=(before.state[0], previous.after), prepare=change)
        and _same_target(original, before, env)
    )


def shared_changes(history: Iterable[Change]) -> dict[str, Change]:
    return {b.record: (b, old, ok) for b, old, ok in history if old.prepare and old.prepare.shared}


def settings_current(
    start: Start,
    latest: dict[str, Change],
    case: Case,
    batch: Batch,
    live: Live | None,
    *,
    dispatch: ReportEnv | None = None,
) -> bool:
    """Before dispatch, also check that shared changes were approved for the current target."""
    required = set(case.shared)
    if live and live.prepare:
        if live.prepare.shared:
            required.discard(batch.record)
        elif any(batch.record in c.shared for c in start.cases):
            return False
    for alias, (prior, before, verified) in latest.items():
        if live and live.prepare and alias == batch.record:
            continue
        expected = before.row(result=True)
        markers = (*live.flags, *live.settings, *live.row()) if live else ()
        referenced = (
            live
            and live.agency == before.agency
            and (
                live.identity == before.identity
                or bool({s for s, _ in expected} & {s for s, _ in (*live.flags, *live.settings)})
            )
        )
        if not referenced and alias not in required and prior.case != batch.case and alias != batch.record:
            continue
        if (
            not verified
            or not live
            or (live.account, live.agency, live.role) != (before.account, before.agency, before.role)
            or (prior.build, prior.revision) != (batch.build, batch.revision)
            or not set(expected).issubset(markers)
            or dispatch
            and not _same_target(prior, before, dispatch)
        ):
            return False
        required.discard(alias)
    return not required


def check_history(events: list[Event], batch: Batch, live: Live, env: ReportEnv) -> None:
    matched = False
    for prior, before, verified in changes(events):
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
            if not _restore(prior, before, batch, live, env):
                raise SettingsError("Never repeat preparation or overwrite another change.")
            matched = True
    if live.prepare and live.prepare.restore and not matched:
        raise SettingsError("No matching preparation to restore.")


def cleanup(history: Iterable[Change]) -> list[str]:
    work = {}
    for batch, live, verified in history:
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
