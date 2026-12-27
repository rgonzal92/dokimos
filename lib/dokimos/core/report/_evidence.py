"""Answer questions about one run without handing out its journal."""

from collections.abc import Iterator

import msgspec

from dokimos.core import SettingsError
from dokimos.core.report._correction import CaseEvidence
from dokimos.core.report._env import BATCH_ID, DEFAULT_ENV, ReportEnv
from dokimos.core.report._events import ID, Observation, Rollout, Start
from dokimos.core.report._grading import Grading, missing_image
from dokimos.core.report._journal import _folder, read_run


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
        """Keep each case's latest link and every confirmed recurrence on the current revision."""
        claims = self._grading.state.claims.values()
        latest = {a.case: a for a in claims if a.finding == finding}
        for claim in claims:
            if claim.finding:
                if latest.get(claim.case) != claim:
                    continue
            elif claim.batch not in self._grading.outcome(claim.case).failed_batches:
                continue
            item = self.assessed(claim.batch)
            if claim.finding and any(missing_image(o, self._grading.image_bytes) for o in item.proof):
                raise SettingsError(
                    "Cannot verify the Finding. A linked screenshot is unavailable. "
                    "Run dokimos report <run> to find the affected case."
                )
            yield item


def _has_run(run: str, env: ReportEnv) -> bool:
    if not ID.fullmatch(run):
        return False
    try:
        _folder(run, env, create=False)
    except FileNotFoundError:
        return False
    return True


def load_run(run: str, *, env: ReportEnv = DEFAULT_ENV, allow_batch: bool = False) -> RunEvidence:
    """Prefer the literal run ID even when --prior-runs also accepts issued batch IDs."""
    if allow_batch and BATCH_ID.fullmatch(run) and not _has_run(run, env):
        return load_batch(run, env=env)
    state, interrupted = read_run(run, env)
    if interrupted:
        raise SettingsError("Interrupted report entry. Keep the original journal and never replay.")
    return RunEvidence(run, state.start, Grading(state, env))


def load_batch(
    batch: str, *, env: ReportEnv = DEFAULT_ENV, page: dict[str, RunEvidence | None] | None = None
) -> RunEvidence:
    """Read the run that issued the batch, sharing reads only within one page."""
    if not (match := BATCH_ID.fullmatch(batch)):
        raise SettingsError("Invalid --batch. Copy the full batch ID, starting with b., from the Run Report.")
    name = match[1]
    if page is None:
        page = {}
    if name not in page:
        page[name] = None
        page[name] = load_run(name, env=env)
    run = page[name]
    if run is None or batch not in run._grading.state.issued_ids:
        raise SettingsError("Batch ID not issued by this run. Copy the batch ID from the Run Report.")
    return run
