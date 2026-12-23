"""Answer questions about one run without handing out its journal."""

from collections.abc import Iterator

import msgspec

from dokimos.core import SettingsError
from dokimos.core.report._correction import CaseEvidence
from dokimos.core.report._env import DEFAULT_ENV, ReportEnv, run_of
from dokimos.core.report._events import Observation, Rollout, Start
from dokimos.core.report._grading import Grading
from dokimos.core.report._journal import read_run


class RunEvidence(msgspec.Struct, frozen=True):
    run: str
    start: Start
    _grading: Grading

    @property
    def deployment(self) -> Rollout | None:
        return next(reversed(self._grading.state.rollouts), None)

    def verdict(self, case_id: str) -> str:
        if case_id not in self._grading.state.cases:
            raise ValueError
        return self._grading.outcome(case_id).verdict

    def observations(self, case_id: str) -> list[Observation]:
        return [o for o in self._grading.state.observations if o.began.binding.case == case_id]

    def proof(self, case_id: str, attempt: int) -> list[Observation]:
        """Return one Attempt's observations once it has an assessment."""
        if (case_id, attempt) not in self._grading.state.claims:
            return []
        return [o for o in self.observations(case_id) if o.began.binding.attempt == attempt]

    def assessed(self, batch: str, *, current: bool = True) -> CaseEvidence:
        """Grade the Attempt that ended with this batch. A later Attempt blocks a current PASS."""
        state = self._grading.state
        record = state.assessed.get(batch)
        if not self.start.started_ms or not record:
            raise ValueError("A batch must end exactly one assessed Attempt.")
        found, case = self._grading.evidence(record), record.decision.case
        if current and found.verdict == "PASS":
            if state.attempts[case][-1].decision != record.decision or self.verdict(case) != "PASS":
                found = msgspec.structs.replace(found, verdict="BLOCKED")
        return msgspec.structs.replace(found, proof=found.proof.copy())

    def linked(self, finding: str) -> Iterator[CaseEvidence]:
        """Yield each case whose latest relevant claim names this Finding or an unlinked failure."""
        latest = {
            a.case: a
            for a in self._grading.state.claims.values()
            if a.finding == finding or not a.finding and a.conclusion == "contradiction"
        }
        for claim in latest.values():
            yield self.assessed(claim.batch)


def load_run(ref: str, *, env: ReportEnv = DEFAULT_ENV) -> RunEvidence:
    """Read a complete run by its run ID or by the ID of any of its batches."""
    run = run_of(ref)
    state, interrupted = read_run(run, env)
    if interrupted:
        raise SettingsError("Interrupted report entry. Keep the original journal and never replay.")
    return RunEvidence(run, state.start, Grading(state, env))
