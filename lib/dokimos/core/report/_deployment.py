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
from dokimos.core.report._revisions import known_revision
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
    """Whether an ordinary check may be graded without a revision (ADR-0019)."""
    return bool(
        (start.unrecorded or batch.revision_unconfigured)
        and batch.revision_source == "unknown"
        and d.rule in ("Current", "Ticket + Code")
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
        raise SettingsError(
            "batch.environment changed. Recheck Deployment Evidence for the target environment."
        )
    if not issued and rollout:
        parts = dict(zip(case.dependencies, rollout.revisions(case), strict=False))
        batch = replace(batch, components=parts)
    return replace(batch, environment=target)


def configured_revision(start: Start, batch: Batch) -> bool:
    return bool(start.configured_revision == batch.revision != batch.build and known_revision(batch.revision))


def provenance(state: RunState, batch: Batch, active: Decision, env: ReportEnv) -> Batch:
    source, case = batch.revision_source, state.cases[batch.case]
    rollout = case_rollout(state.start, case, state.rollouts[-1] if state.rollouts else None)
    if not rollout and configured_revision(state.start, batch):
        return replace(batch, revision_source="config")
    if source == "config":
        raise SettingsError("Use config only for the saved Workspace revision without a component rollout.")
    return _provenance(batch, active, env, state.start, case, rollout)


def _provenance(
    batch: Batch, active: Decision, env: ReportEnv, start: Start, case: Case, rollout: Rollout | None
) -> Batch:
    source = batch.revision_source
    if batch.revision.lower() in UNKNOWN_REVISIONS or source == "unknown":
        unconfigured = (
            batch.revision == "unknown"
            and not (start.configured_revision or start.versions or start.unrecorded or rollout)
            and not active.deployment
        )
        return replace(batch, revision_source="unknown", revision_unconfigured=unconfigured)
    proof = active.deployment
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
        for p in start.versions
    ):
        source = "history"
    elif source in ("observed", "history"):
        raise SettingsError(
            "Supply matching Deployment Evidence for batch.revision_source or use declared or unknown."
        )
    return replace(batch, revision_source=source or "declared")


def _single_binding(active: Decision, batch: Batch) -> bool:
    return bool(
        batch.revision_source == "config" or active.deployment or active.conditions and active.checkpoint
    )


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
        return bind(batch, case, None, env, issued=issued) if batch.revision_source == "config" else batch
    if batch.navigation or batch.checks or rollout or _single_binding(active, batch):
        batch = bind(batch, case, rollout, env, issued=issued)
    if refusal := _refusal(state.start, case, active, batch, env.now_ms(), rollout):
        raise SettingsError(refusal)
    return batch


def _proof_refusal(proof: Deployment, batch: Batch, since: int, at: int, start: int, *, latest: str) -> str:
    if proof.observed_ms < start:
        return (
            f"Deployment Evidence observed_ms precedes run start ({start}). "
            "Observe the running revision again."
        )
    if proof.observed_ms < since:
        return f"Observe Deployment Evidence at or after the prior batch or deployment record ({since})."
    if proof.observed_ms <= 0:
        return "Deployment Evidence needs a positive observed_ms. Record the actual observation time."
    if proof.observed_ms > at:
        return f"Deployment Evidence observed_ms is after the {latest} time ({at}). Verify the actual time."
    if not proof.environment or proof.environment != batch.environment:
        return "Deployment Evidence environment differs from the target. Observe the revision on that target."
    if not known_revision(proof.component):
        return "Deployment Evidence component ID is invalid or unknown. Record a known component ID."
    if not known_revision(proof.revision):
        return "Deployment Evidence revision ID is invalid or unknown. Record a known application revision."
    if proof.revision == batch.build:
        return "Deployment Evidence uses the Dokimos build as its revision. Record the application revision."
    return ""


def _missing_revisions(start: Start, case: Case, batch: Batch, rollout: Rollout) -> str:
    if not case.dependencies:
        return "Declare case dependencies for component Deployment Evidence."
    for name in case.dependencies:
        entries = [proof for proof in rollout.components if proof.component == name]
        if not entries:
            return "A case dependency is missing from deployment.components. Record its running revision."
        if len(entries) > 1:
            return "A case dependency is duplicated in deployment.components. Keep one current entry."
        failure = _proof_refusal(
            entries[0], batch, rollout.since, rollout.at, start.started_ms, latest="deployment"
        )
        if failure:
            return failure
    return "Record current Deployment Evidence for every dependency."


def _config_applies(start: Start, case: Case, d: Decision) -> bool:
    return not case.dependencies or (
        d.rule in ("Current", "Ticket + Code")
        and not d.general
        and all(name in start.unrecorded for name in case.dependencies)
    )


def _single_refusal(start: Start, case: Case, d: Decision, batch: Batch, at: int) -> str:
    if batch.revision_source == "config" and configured_revision(start, batch):
        if d.revision and d.revision != batch.revision:
            return "Use the saved Workspace revision in decision.revision."
        if _config_applies(start, case, d):
            return ""
    if case.dependencies and not unrecorded(start, case, d, batch):
        return "Case dependencies require a component rollout. Record deployment.components."
    if not d.requires_deployment(start, case) or d.deployed(start, batch, at):
        return ""
    return _single_proof_refusal(start, d, batch, at)


def _single_proof_refusal(start: Start, d: Decision, batch: Batch, at: int) -> str:
    if not (proof := d.deployment):
        if start.configured_revision:
            return "VERIFY FIX needs the saved Workspace revision and a matching decision.revision."
        return "VERIFY FIX needs decision.deployment. Observe the running revision and link the correction."
    if failure := _proof_refusal(proof, batch, start.started_ms, at, start.started_ms, latest="batch"):
        return failure
    if proof.revision != batch.revision:
        return "batch.revision differs from decision.deployment.revision. Use the observed revision."
    if d.revision and d.revision != proof.revision:
        return "decision.revision differs from decision.deployment.revision. Use the observed revision."
    if not known_revision(d.deployment_fix):
        return "VERIFY FIX needs a known decision.deployment_fix. Record the linked correction."
    return "decision.deployment_fix is not linked by decision.deployment. Confirm it on this revision."


def _refusal(start: Start, case: Case, d: Decision, batch: Batch, at: int, rollout: Rollout | None) -> str:
    if batch.revision_source == "config" and (rollout or not configured_revision(start, batch)):
        return "Use config only for the saved Workspace revision without a component rollout."
    if not rollout:
        return _single_refusal(start, case, d, batch, at)
    if batch.build != rollout.build:
        return "Batch build differs from the active rollout. Confirm the rollout and request a fresh batch."
    if batch.environment != rollout.environment:
        return (
            "batch.environment differs from the active rollout. Recheck evidence on the target environment."
        )
    if failure := _rollout_refusal(start, case, d, batch, rollout, at):
        return failure
    if not d.requires_deployment(start, case) or rollout.linked(case, d.deployment_fix):
        return ""
    if not known_revision(d.deployment_fix):
        return "VERIFY FIX needs a known decision.deployment_fix. Record the linked correction."
    return (
        "Link decision.deployment_fix to every fix_components entry, or every dependency if none are named."
    )


def _rollout_refusal(start: Start, case: Case, d: Decision, batch: Batch, rollout: Rollout, at: int) -> str:
    if not (versions := rollout.revisions(case)):
        return _missing_revisions(start, case, batch, rollout)
    if versions[0] != batch.revision:
        return "batch.revision differs from the first dependency. Use that dependency's revision."
    if batch.components != dict(zip(case.dependencies, versions, strict=True)):
        return "batch.components differ from the active rollout. Request a fresh batch."
    if d.revision and d.revision != batch.revision:
        return "decision.revision differs from the first dependency. Use that dependency's revision."
    if failure := _rollout_time_refusal(start, rollout, at):
        return failure
    if d.deployment:
        return "Omit decision.deployment with an active component rollout. Use deployment.components."
    if not d.conditions.strip():
        return "Record current decision.conditions for this component rollout."
    return ""


def _rollout_time_refusal(start: Start, rollout: Rollout, at: int) -> str:
    if rollout.since < start.started_ms:
        return f"Deployment Evidence predates run start ({start.started_ms}). Record it again during the run."
    if rollout.at < rollout.since:
        return (
            f"Deployment record precedes the prior batch or deployment ({rollout.since}). "
            "Record fresh evidence."
        )
    if rollout.at > at:
        return f"Deployment record is later than the batch time ({at}). Verify the actual time."
    return ""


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
    return not _refusal(start, case, decision, batch, at, rollout)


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
