"""Hold one assessed Attempt, and decide whether a later one proves its fix."""

from hashlib import sha256

import msgspec

from dokimos.core.report._deployment import configured_revision
from dokimos.core.report._env import DEFAULT_ENV, IMAGE_LIMIT, ReportEnv, run_of
from dokimos.core.report._events import (
    Assessment,
    Case,
    Decision,
    Deployment,
    Intermittent,
    Observation,
    Rollout,
    Start,
    known_revision,
)


def describe(parts: tuple[Deployment, ...], missing: dict[str, str]) -> str:
    """Each part with its revision and source, in one line."""
    known = [f"{p.component} {p.revision} ({p.source})" for p in parts]
    return " · ".join([*known, *(f"{name} unrecorded" for name in missing)])


class CaseEvidence(msgspec.Struct, frozen=True):
    """One assessed Attempt. Saved Findings hash these fields in this order (ADR-0016)."""

    start: Start
    case: Case
    decision: Decision
    proof: list[Observation]
    assessment: Assessment
    verdict: str
    deployment: Rollout | None

    @property
    def run(self) -> str:
        return run_of(self.assessment.batch)

    def uses_config(self) -> bool:
        batch = self.proof[0].began.binding
        return bool(
            not self.deployment
            and batch.revision_source == "config"
            and configured_revision(self.start, batch)
        )

    def versions(self) -> str:
        """The parts GitLab reported to this run, with any version it could not supply."""
        if not (self.start.versions or self.start.unrecorded):
            return ""
        release = self.deployment
        parts = release.components if release else self.start.versions
        missing = release.unrecorded if release else self.start.unrecorded
        return describe(parts, missing)

    def finished(self) -> int:
        last = self.proof[-1]
        return last.began.at + last.duration_ms

    def digest(self, env: ReportEnv = DEFAULT_ENV) -> str:
        remaining = IMAGE_LIMIT
        images = []
        for item in self.proof:
            for filename in (item.screenshot, item.last_clean and item.last_clean[1]):
                if not filename:
                    continue
                path = env.image(filename)
                if path.parent != env.runs / self.run:
                    raise ValueError
                size, fingerprint = env.image_info(path, remaining)
                remaining -= size
                images.append(fingerprint)
        return sha256(msgspec.json.encode((self, images))).hexdigest()

    def identity(self) -> tuple[object, ...]:
        d = self.decision
        live = d.live
        return (
            d.expected,
            d.source,
            d.conditions,
            d.checkpoint,
            self.case.transition,
            self.case.protected,
            sorted(self.case.shared),
            sorted(self.case.prerequisites),
            d.general and (d.general.application, d.general.role, d.general.prerequisites),
            live
            and (
                live.account,
                live.agency,
                live.role,
                live.state,
                live.flags,
                live.settings,
                live.comparison,
            ),
        )


def _sufficient(old: Intermittent | None, new: Intermittent | None) -> bool:
    if not old:
        return True
    return bool(
        new
        and new.threshold >= old.threshold
        and new
        == msgspec.structs.replace(
            old,
            generation=(old.generation[0], new.generation[1]),
            threshold=new.threshold,
            rationale=new.rationale,
        )
    )


def _deployed_change(old: CaseEvidence, new: CaseEvidence) -> bool:
    """Require the linked correction's parts to run a new revision since the failure."""
    failed, first = old.proof[-1].began, new.proof[0].began
    before, now, d = failed.binding, first.binding, new.decision
    if new.deployment:
        if new.deployment.since < failed.at or not new.deployment.linked(new.case, d.deployment_fix):
            return False
        if old.uses_config():
            return len(old.case.dependencies) == 1 and before.revision != now.revision
        return any(
            k in before.components and k in now.components and before.components[k] != now.components[k]
            for k in new.case.fix_components or new.case.dependencies
        )
    if new.uses_config():
        return (not old.deployment or len(old.case.dependencies) == 1) and before.revision != now.revision
    old_part, part = old.decision.deployment, d.deployment
    return bool(
        part
        and (not old_part or part.component == old_part.component)
        and part.observed_ms >= failed.at
        and d.deployed(new.start, now, first.at)
        and before.revision != now.revision
    )


def _same_live(old: CaseEvidence, new: CaseEvidence) -> bool:
    before, now = old.decision.live, new.decision.live
    if not before or not before.release:
        return before == now
    return (
        before.release[1] == old.proof[-1].began.binding.revision
        and now is not None
        and now.release == (before.release[0], new.proof[0].began.binding.revision)
        and msgspec.structs.replace(before, release=now.release) == now
    )


def verifies_fix(old: CaseEvidence, new: CaseEvidence) -> bool:
    """Require the original failure's conditions on a changed deployed revision, within or across runs."""
    failed, d = old.decision, new.decision
    if old.case.api and old.case.api != new.case.api:
        return False
    scan = old.case.accessibility
    if scan and scan.required and scan != new.case.accessibility:
        return False
    if not new.start.started_ms:
        return bool(d.deployment_fix.strip())
    before, now = old.proof[-1].began.binding, new.proof[0].began.binding
    return bool(
        old.verdict == "FAIL"
        and known_revision(before.revision)
        and before.revision_source != "unknown"
        and failed.conditions.strip()
        and failed.checkpoint.strip()
        and old.identity() == new.identity()
        and _same_live(old, new)
        and _sufficient(failed.intermittent, d.intermittent)
        and (before.record, before.environment) == (now.record, now.environment)
        and old.case.dependencies[:1] == new.case.dependencies[:1]
        and set(old.case.dependencies[1:]) == set(new.case.dependencies[1:])
        and set(old.case.fix_components) <= set(new.case.fix_components or new.case.dependencies)
        and (old.run != new.run or new.uses_config() or failed.deployment_fix in ("", d.deployment_fix))
        and _deployed_change(old, new)
    )
