"""Answer questions about one run without handing out its journal."""

import re
from collections.abc import Iterator
from hashlib import sha256

import msgspec

from dokimos.core import SettingsError
from dokimos.core.files import read_regular
from dokimos.core.report._deployment import timeline
from dokimos.core.report._env import DEFAULT_ENV, ReportEnv
from dokimos.core.report._events import (
    Assessment,
    Case,
    Decision,
    Event,
    Intermittent,
    Observation,
    Rollout,
    Start,
)
from dokimos.core.report._grading import grade, outcome
from dokimos.core.report._journal import read_events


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
        return self.assessment.batch.split(".", 2)[-1]

    def finished(self) -> int:
        last = self.proof[-1]
        return last.began.at + last.duration_ms

    def digest(self, env: ReportEnv = DEFAULT_ENV) -> str:
        remaining = 64 * 1024 * 1024
        images = []
        for item in self.proof:
            for filename in (item.screenshot, item.last_clean and item.last_clean[1]):
                if not filename:
                    continue
                path = env.image(filename)
                if path.parent != env.runs / self.run or path.suffix != ".png":
                    raise ValueError
                data = read_regular(path, limit=remaining, private=env.private)
                if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError
                remaining -= len(data)
                images.append(sha256(data).hexdigest())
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


class RunEvidence(msgspec.Struct, frozen=True):
    run: str
    start: Start
    _events: list[Event]
    _env: ReportEnv

    @property
    def deployment(self) -> Rollout | None:
        return next((e for e in reversed(self._events) if isinstance(e, Rollout)), None)

    def verdict(self, case_id: str) -> str:
        (case,) = [c for c in self.start.cases if c.id == case_id]
        return outcome(self.start, case, self._events, self._env).verdict

    def observations(self, case_id: str) -> list[Observation]:
        return [e for e in self._events if isinstance(e, Observation) and e.began.binding.case == case_id]

    def proof(self, case_id: str, attempt: int) -> list[Observation]:
        """Return one Attempt's observations once it has an assessment."""
        if not any(
            isinstance(e, Assessment) and (e.case, e.attempt) == (case_id, attempt) for e in self._events
        ):
            return []
        return [o for o in self.observations(case_id) if o.began.binding.attempt == attempt]

    def assessed(self, batch: str, *, current: bool = True) -> CaseEvidence:
        """Grade the Attempt that ended with this batch. A later Attempt blocks a current PASS."""
        start, events = self.start, self._events
        if not start.started_ms:
            raise ValueError
        (a,) = [e for e in events if isinstance(e, Assessment) and e.batch == batch]
        (case,) = [c for c in start.cases if c.id == a.case]
        position = events.index(a) + 1
        releases, attempts = timeline(start, events[:position], case)
        (attempt,) = [entry for entry in attempts if entry.assessment == a]
        if not attempt.proof or attempt.proof[-1].began.binding.batch != batch:
            raise ValueError
        release = releases[attempt.epoch - 1] if attempt.epoch else None
        verdict = grade(start, case, attempt, release, self._env)
        if current and verdict == "PASS":
            if self.verdict(case.id) != "PASS" or any(
                isinstance(e, Decision)
                and e.case == case.id
                and e.rule not in ("Prerequisite", "Preparation")
                for e in events[position:]
            ):
                verdict = "BLOCKED"
        return CaseEvidence(start, case, attempt.decision, attempt.proof, a, verdict, release)

    def linked(self, finding: str) -> Iterator[CaseEvidence]:
        """Yield each case whose latest relevant claim names this Finding or an unlinked failure."""
        latest = {
            e.case: e
            for e in self._events
            if isinstance(e, Assessment)
            and (e.finding == finding or not e.finding and e.conclusion == "contradiction")
        }
        for claim in latest.values():
            yield self.assessed(claim.batch)


def load_run(ref: str, *, env: ReportEnv = DEFAULT_ENV) -> RunEvidence:
    """Read a complete run by its run ID or by the ID of any of its batches."""
    batch = re.fullmatch(r"b\.[0-9a-f]{12}\.(.+)", ref)
    run = batch[1] if batch else ref
    events, interrupted = read_events(run, env)
    if interrupted:
        raise SettingsError("Interrupted report entry. Keep the original journal and never replay.")
    if not isinstance(start := events[0], Start):
        raise ValueError
    return RunEvidence(run, start, events, env)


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


def verifies_fix(old: CaseEvidence, new: CaseEvidence) -> bool:
    """Require the original failure's conditions on a changed deployed revision."""
    before, now = old.proof[-1].began.binding, new.proof[0].began.binding
    if (
        old.verdict != "FAIL"
        or old.identity() != new.identity()
        or old.decision.live != new.decision.live
        or not _sufficient(old.decision.intermittent, new.decision.intermittent)
        or before.record != now.record
        or before.environment != now.environment
        or old.case.dependencies != new.case.dependencies
        or not set(old.case.fix_components) <= set(new.case.fix_components or new.case.dependencies)
    ):
        return False
    if new.deployment:
        parts = new.case.fix_components or new.case.dependencies
        return any(before.components.get(k) != now.components[k] for k in parts)
    old_part, part = old.decision.deployment, new.decision.deployment
    return bool(
        part and (not old_part or part.component == old_part.component) and before.revision != now.revision
    )
