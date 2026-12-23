"""Tie recorded work to the revisions running at that time (ADR-0016, ADR-0019)."""

import msgspec
from msgspec.structs import replace

from dokimos.core import SettingsError
from dokimos.core.report._env import ReportEnv
from dokimos.core.report._events import (
    UNKNOWN_REVISIONS,
    Batch,
    Began,
    Case,
    Decision,
    Deployment,
    Rollout,
    Start,
    Visit,
)
from dokimos.core.report._state import Attempt, RunState


class DeploymentHistory(msgspec.Struct, frozen=True):
    """What the configured GitLab targets answered. Reasons and notes are fixed text."""

    components: tuple[Deployment, ...] = ()
    unrecorded: dict[str, str] = {}
    notes: dict[str, str] = {}

    def notice(self) -> str:
        lines = [
            f"{p.component} {p.revision} from GitLab. "
            + ("Linked " + ", ".join(p.links) if p.links else self.notes.get(p.component, ""))
            for p in self.components
        ]
        return "\n".join([*lines, *revision_gaps(self.unrecorded)])


UNRECORDED = "Application revision unrecorded"


def revision_gaps(unrecorded: dict[str, str]) -> list[str]:
    return [f"{UNRECORDED} for {name}. {reason}" for name, reason in unrecorded.items()]


def fill[E: Start | Rollout](event: E, fetched: DeploymentHistory) -> E:
    """Add the fetched versions. A version the caller supplies for a deployment record stays."""
    if isinstance(event, Start):
        return replace(event, versions=fetched.components, unrecorded=fetched.unrecorded)
    configured = bool(fetched.components or fetched.unrecorded)
    for proof in event.components:
        confirm(proof, fetched.components, configured)
    supplied = {p.component for p in event.components}
    missing = tuple(p for p in fetched.components if p.component not in supplied)
    unrecorded = {name: why for name, why in fetched.unrecorded.items() if name not in supplied}
    return replace(event, components=event.components + missing, unrecorded=unrecorded)


def confirm(proof: Deployment, fetched: tuple[Deployment, ...], configured: bool) -> None:
    """With GitLab configured, only its own evidence or the user can link a correction."""
    if proof.links:
        raise SettingsError("Omit deployment links. Dokimos reads them from GitLab.")
    if not configured or proof.source == "user":
        return
    if proof.source == "history":
        raise SettingsError(
            "Omit history entries. Dokimos reads them from GitLab. Declare case dependencies for VERIFY FIX."
        )
    if proof.correction and not any(
        (p.component, p.revision) == (proof.component, proof.revision) and proof.correction in p.links
        for p in fetched
    ):
        raise SettingsError(
            "GitLab links no such correction to this revision. Ask the user or leave it BLOCKED."
        )


def opening(start: Start) -> Rollout | None:
    """The first deployment record of a run whose cases name their parts."""
    named = any(c.dependencies for c in start.cases if c.id in start.selected)
    if not named or not start.versions:
        return None
    return Rollout("start", start.versions, unrecorded=start.unrecorded)


def case_rollout(start: Start, case: Case, rollout: Rollout | None) -> Rollout | None:
    if rollout and rollout.reason == "start" and start.versions and rollout.components == start.versions:
        if not case.dependencies or start.unrecorded.keys() & set(case.dependencies):
            return None
    return rollout


def unrecorded(start: Start, case: Case, d: Decision, batch: Batch) -> bool:
    """Whether an ordinary check may be graded without a revision because GitLab supplied none."""
    return bool(
        start.unrecorded
        and batch.revision_source == "unknown"
        and d.rule == "Current"
        and not d.general
        and not d.requires_deployment(start, case)
    )


def revision_blocks(start: Start, case: Case, decision: Decision, batch: Batch) -> bool:
    unknown = batch.revision.lower() in UNKNOWN_REVISIONS or batch.revision_source == "unknown"
    return unknown and not unrecorded(start, case, decision, batch)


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
    rollout = case_rollout(state.start, case, state.rollouts[-1] if state.rollouts else None)
    if rollout and case.dependencies:
        parts = rollout.components
        proof = next((c for c in parts if c.component == case.dependencies[0]), None)
    live = batch.visit.live if batch.visit else active.live
    if proof and proof.revision == batch.revision and proof.current(env.target(), batch.build, env.now_ms()):
        source = "observed" if proof.source == "visible" else proof.source
    elif live and live.release and live.release[1] == batch.revision:
        source = "observed"
    elif not rollout and any(
        p.revision == batch.revision and p.current(env.target(), batch.build, env.now_ms())
        for p in state.start.versions
    ):
        source = "history"
    elif source in ("observed", "history"):
        raise SettingsError(
            "Supply matching Deployment Evidence for batch.revision_source or use declared or unknown."
        )
    return replace(batch, revision_source=source or "declared")


def check(state: RunState, batch: Batch, active: Decision, env: ReportEnv, *, issued: bool) -> Batch:
    """Bind a new batch to the live deployment, or recheck one that was issued before."""
    case = state.cases[batch.case]
    rollout = case_rollout(state.start, case, state.rollouts[-1] if state.rollouts else None)
    if not issued:
        batch = provenance(state, batch, active, env)
    if batch.visit:
        check_arrival(case, batch, batch.visit, active, rollout)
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


def check_arrival(case: Case, batch: Batch, visit: Visit, d: Decision, rollout: Rollout | None) -> None:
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
        or rollout
    ):
        raise SettingsError(
            "Check batch.visit against the approved prerequisite, route and release. Stop if they differ."
        )


def permits(
    start: Start, case: Case, decision: Decision, batch: Batch, at: int, rollout: Rollout | None
) -> bool:
    required = decision.requires_deployment(start, case)
    if not rollout:
        partless = not case.dependencies or unrecorded(start, case, decision, batch)
        return partless and (not required or decision.deployed(start, batch, at))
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
