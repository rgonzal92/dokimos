"""Answer questions about one run without handing out its journal."""

import re
from collections.abc import Iterator

import msgspec

from dokimos.core import SettingsError
from dokimos.core.report._correction import CaseEvidence
from dokimos.core.report._deployment import timeline
from dokimos.core.report._env import DEFAULT_ENV, ReportEnv
from dokimos.core.report._events import (
    Assessment,
    Decision,
    Event,
    Observation,
    Rollout,
    Start,
)
from dokimos.core.report._grading import case_evidence, outcome
from dokimos.core.report._journal import read_events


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
        found = case_evidence(start, case, attempt, a, releases, self._env)
        if current and found.verdict == "PASS":
            if self.verdict(case.id) != "PASS" or any(
                isinstance(e, Decision)
                and e.case == case.id
                and e.rule not in ("Prerequisite", "Preparation")
                for e in events[position:]
            ):
                return msgspec.structs.replace(found, verdict="BLOCKED")
        return found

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
