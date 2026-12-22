from dataclasses import dataclass, field

from dokimos.core import SettingsError
from dokimos.core.report._env import ReportEnv
from dokimos.core.report._events import (
    UNKNOWN_REVISIONS,
    Assessment,
    Batch,
    Began,
    Case,
    Decision,
    Event,
    Observation,
    Rollout,
    Start,
)


def stamp(events: list[Event], rollout: Rollout, env: ReportEnv) -> None:
    start = events[0]
    if not isinstance(start, Start) or not start.started_ms:
        raise SettingsError(
            "Deployment requires a started run with start.started_ms. Preserve the original history."
        )
    rollout.since = next(
        (e.at for e in reversed(events) if isinstance(e, (Began, Rollout))), start.started_ms
    )
    first = next((e for e in events if isinstance(e, Rollout)), None)
    target = env.target()
    rollout.environment = target if not first or first.environment == target else ""
    rollout.at, rollout.build = env.now_ms(), env.build()


def bind(event: Batch | Began, case: Case, rollout: Rollout | None, env: ReportEnv) -> None:
    target = env.target()
    if isinstance(event, Batch):
        event.environment = target
        if rollout:
            event.components = dict(zip(case.dependencies, rollout.revisions(case), strict=False))
    elif event.binding.environment != target:
        raise SettingsError("Target environment changed. Recheck Deployment Evidence.")


def provenance(batch: Batch, active: Decision, case: Case, roll: Rollout | None, env: ReportEnv) -> None:
    if batch.revision.lower() in UNKNOWN_REVISIONS or batch.revision_source == "unknown":
        batch.revision_source = "unknown"
        return
    proof = active.deployment
    if roll and case.dependencies:
        proof = next((c for c in roll.components if c.component == case.dependencies[0]), None)
    live = batch.visit.live if batch.visit else active.live
    if proof and proof.revision == batch.revision and proof.current(env.target(), batch.build, env.now_ms()):
        batch.revision_source = "observed" if proof.source == "visible" else proof.source
    elif live and live.release and live.release[1] == batch.revision:
        batch.revision_source = "observed"
    elif batch.revision_source in ("observed", "history"):
        raise SettingsError(
            "Supply matching Deployment Evidence for batch.revision_source or use declared or unknown."
        )
    elif batch.revision_source is None:
        batch.revision_source = "declared"


def check(
    events: list[Event], event: Batch | Began, active: Decision, case: Case, start: Start, env: ReportEnv
) -> None:
    batch = event.binding if isinstance(event, Began) else event
    rollout = next((e for e in reversed(events) if isinstance(e, Rollout)), None)
    if isinstance(event, Batch):
        provenance(batch, active, case, rollout, env)
    if batch.visit:
        arrival(events, event, active, case, env)
    if active.rule == "Prerequisite":
        return
    if batch.checks or rollout or active.deployment or active.conditions and active.checkpoint:
        bind(event, case, rollout, env)
    if not permits(start, case, active, batch, env.now_ms(), rollout):
        raise SettingsError(
            "Check current Deployment Evidence and conditions. VERIFY FIX needs a linked correction."
        )


def arrival(events: list[Event], event: Batch | Began, d: Decision, case: Case, env: ReportEnv) -> None:
    batch = event.binding if isinstance(event, Began) else event
    visit = batch.visit
    if (
        not visit
        or d.rule != "Prerequisite"
        or d.live
        or d.general
        or d.deployment
        or d.source != "User this run"
        or d.confirmed_intent
        or d.deployment_fix
        or d.expected != "Open " + visit.live.route.replace(":id", str(visit.number))
        or case.intent != "CHECK BEHAVIOR"
        or case.transition
        or case.dependencies
        or case.pages != [visit.live.route]
        or batch.revision.lower() in UNKNOWN_REVISIONS
        or d.revision
        and d.revision != batch.revision
        or not visit.live.release
        or visit.live.release[1] != batch.revision
        or any(isinstance(e, Rollout) for e in events)
    ):
        raise SettingsError(
            "Check batch.visit against the approved prerequisite, route and release. Stop if they differ."
        )
    bind(event, case, None, env)


def permits(
    start: Start, case: Case, decision: Decision, batch: Batch, at: int, rollout: Rollout | None
) -> bool:
    required = decision.requires_deployment(start, case)
    if not rollout:
        return not case.dependencies and (not required or decision.deployed(start, batch, at))
    versions = rollout.revisions(case)
    return bool(
        versions
        and versions[0] == batch.revision
        and batch.components == dict(zip(case.dependencies, versions, strict=True))
        and (not decision.revision or decision.revision == batch.revision)
        and start.started_ms <= rollout.since <= rollout.at <= at
        and (batch.build, batch.environment) == (rollout.build, rollout.environment)
        and not decision.deployment
        and decision.conditions.strip()
        and (not required or rollout.linked(case, decision.deployment_fix))
    )


@dataclass
class Attempt:
    decision: Decision
    epoch: int
    issued: int = 0
    proof: list[Observation] = field(default_factory=list)
    assessment: Assessment | None = None


def timelines(start: Start, events: list[Event]) -> tuple[list[Rollout], dict[str, list[Attempt]]]:
    deployments: list[Rollout] = []
    attempts: dict[str, list[Attempt]] = {}
    active: dict[str, Attempt] = {}
    for e in events:
        if isinstance(e, Rollout):
            deployments.append(e)
            active.clear()
        elif isinstance(e, Decision):
            if e.case in active and e.offset:
                active[e.case].decision = e
            elif not start.started_ms or e.rule not in ("Prerequisite", "Preparation"):
                active[e.case] = Attempt(e, len(deployments))
                attempts.setdefault(e.case, []).append(active[e.case])
            else:
                active.pop(e.case, None)
        elif isinstance(e, Batch) and e.case in active:
            active[e.case].issued += 1
        elif isinstance(e, Observation) and (attempt := active.get(e.began.binding.case)):
            attempt.proof.append(e)
        elif (
            isinstance(e, Assessment)
            and (attempt := active.get(e.case))
            and len(attempt.proof) == attempt.issued
        ):
            attempt.assessment = e
    return deployments, attempts


def retained(case: Case, attempt: Attempt, changes: list[Rollout], versions: tuple[str, ...]) -> str:
    d = attempt.decision
    for deployment in changes:
        if deployment.revisions(case) != versions:
            return "component revisions changed"
        if d.deployment_fix and not deployment.linked(case, d.deployment_fix):
            return "correction unverified"
        check = deployment.checked.get(case.id)
        if not (
            check
            and deployment.since <= check.observed_ms <= deployment.at
            and (check.conditions, check.live) == (d.conditions, d.live)
            and deployment.environment == attempt.proof[0].began.binding.environment
        ):
            return "conditions changed or unverified"
    return ""
