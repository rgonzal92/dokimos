from msgspec.structs import replace

from dokimos.core import SettingsError
from dokimos.core.report._env import ReportEnv
from dokimos.core.report._events import (
    UNKNOWN_REVISIONS,
    Batch,
    Began,
    Case,
    Decision,
    Rollout,
    Start,
    Visit,
)
from dokimos.core.report._state import Attempt, RunState


def stamp(state: RunState, rollout: Rollout, env: ReportEnv) -> Rollout:
    start, target = state.start, env.target()
    if not start.started_ms:
        raise SettingsError(
            "Deployment requires a started run with start.started_ms. Preserve the original history."
        )
    since = next((e.at for e in reversed(state.events) if isinstance(e, (Began, Rollout))), start.started_ms)
    moved = bool(state.rollouts) and state.rollouts[0].environment != target
    return replace(
        rollout, since=since, environment="" if moved else target, at=env.now_ms(), build=env.build()
    )


def bind(batch: Batch, case: Case, rollout: Rollout | None, env: ReportEnv, *, issued: bool) -> Batch:
    target = env.target()
    if issued and batch.environment != target:
        raise SettingsError("Target environment changed. Recheck Deployment Evidence.")
    if not issued and rollout:
        parts = dict(zip(case.dependencies, rollout.revisions(case), strict=False))
        batch = replace(batch, components=parts)
    return replace(batch, environment=target)


def provenance(state: RunState, batch: Batch, active: Decision, env: ReportEnv) -> Batch:
    source, case = batch.revision_source, state.cases[batch.case]
    if batch.revision.lower() in UNKNOWN_REVISIONS or source == "unknown":
        return replace(batch, revision_source="unknown")
    proof = active.deployment
    if state.rollouts and case.dependencies:
        parts = state.rollouts[-1].components
        proof = next((c for c in parts if c.component == case.dependencies[0]), None)
    live = batch.visit.live if batch.visit else active.live
    if proof and proof.revision == batch.revision and proof.current(env.target(), batch.build, env.now_ms()):
        source = "observed" if proof.source == "visible" else proof.source
    elif live and live.release and live.release[1] == batch.revision:
        source = "observed"
    elif source in ("observed", "history"):
        raise SettingsError(
            "Supply matching Deployment Evidence for batch.revision_source or use declared or unknown."
        )
    return replace(batch, revision_source=source or "declared")


def check(state: RunState, batch: Batch, active: Decision, env: ReportEnv, *, issued: bool) -> Batch:
    """Bind a new batch to the live deployment, or recheck one that was issued before."""
    case, rollout = state.cases[batch.case], state.rollouts[-1] if state.rollouts else None
    if not issued:
        batch = provenance(state, batch, active, env)
    if batch.visit:
        check_arrival(state, batch, batch.visit, active)
        batch = bind(batch, case, None, env, issued=issued)
    if active.rule == "Prerequisite":
        return batch
    if batch.checks or rollout or active.deployment or active.conditions and active.checkpoint:
        batch = bind(batch, case, rollout, env, issued=issued)
    if not permits(state.start, case, active, batch, env.now_ms(), rollout):
        raise SettingsError(
            "Check current Deployment Evidence and conditions. VERIFY FIX needs a linked correction."
        )
    return batch


def check_arrival(state: RunState, batch: Batch, visit: Visit, d: Decision) -> None:
    case = state.cases[batch.case]
    if (
        d.rule != "Prerequisite"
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
        or state.rollouts
    ):
        raise SettingsError(
            "Check batch.visit against the approved prerequisite, route and release. Stop if they differ."
        )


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
