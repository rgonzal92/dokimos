"""Run browser batches through an in-process attempt runner, without a browser."""

import asyncio
import fcntl
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from pathlib import Path

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.config import App, StandingApproval, WorkspaceConfig
from dokimos.core.models import Act, Outcome, StepResult
from dokimos.core.models import MacroStep as Step
from dokimos.core.report import (
    AttemptFailure,
    AttemptOutcome,
    AttemptRequest,
    Plan,
    RawConsoleEntry,
    ReportEnv,
    ScreenshotCapture,
    decode_record,
    execute_batch,
    finish_run,
    load_run,
    read_report,
    record_event,
)
from recorded_checks import PNG

pytestmark = pytest.mark.asyncio
SITE = "https://staging.example.test"
RUN = "trial"
COUNTS = dict(console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)
CHECK = Step("check", "css:#tax", "visible")
LIVE = dict(
    route="/orders",
    account=["#account", "Sandbox"],
    agency=["#agency", "North"],
    role=["#role", "Viewer"],
    ready=["h1", "Orders"],
)
ROW = dict(identity=[".order", "Sample"], state=[".state", "Pending"])
PLAN = dict(
    frequency="Often",
    trigger="Sync",
    impact="Wrong tax",
    independence="Fresh number",
    threshold=4,
    rationale="Enough",
    generation=["#cycle", "1"],
    revision="#revision",
    target="css:#tax",
    value="visible",
    visual=False,
)
GRANT = StandingApproval("North", ("save",))
type Reply = AttemptOutcome | Callable[[AttemptRequest], AttemptOutcome]


class Workspace:
    def __init__(self, root: Path) -> None:
        (root / ".dokimos").mkdir(mode=0o700, parents=True)
        self.clock = 0
        self.config = WorkspaceConfig(App(SITE))
        self.off_loop: list[bool] = []
        self.saving, self.release = threading.Event(), threading.Event()
        self.release.set()
        tokens = count(1)
        self.env = ReportEnv(
            workspace=root,
            config=lambda _: self.config,
            build=lambda: "build1",
            now_ns=self.now,
            monotonic_ns=lambda: self.clock,
            effects=lambda: set(),
            token=lambda: f"{next(tokens):012x}",
        )

    def now(self) -> int:
        self.off_loop.append(threading.current_thread() is not threading.main_thread())
        if self.off_loop[-1]:
            self.saving.set()
            self.release.wait(10)
        return 1_700_000_000_000_000_000

    def record(self, **event: object) -> str:
        saved = decode_record(msgspec.json.encode(event).decode())
        assert not isinstance(saved, Plan)
        return record_event(RUN, saved, env=self.env).batch

    def start(self, *, cases: int = 1, **case: object) -> None:
        common = dict(intent="CHECK BEHAVIOR", pages=["/orders"], prerequisites=["Viewer"]) | case
        rows = [common | dict(id=f"C{i}", criteria=[f"Rule {i}"]) for i in range(cases)]
        opening = dict(ticket="INV-1", criteria=[f"Rule {i}" for i in range(cases)], pages=["/orders"])
        selected = [f"C{i}" for i in range(cases)]
        self.record(kind="start", command="test", cases=rows, selected=selected, **opening)

    def decide(self, **extra: object) -> None:
        fields: dict[str, object] = dict(case="C0", attempt=1)
        fields |= dict(note="Check", rule="Current", source="User", expected="Rule 0", checkpoint="Rule 0")
        fields |= dict(authorized=True, verified=True, conditions="Viewer", revision="abc")
        self.record(kind="decision", **(fields | extra))

    def issue(self, **extra: object) -> str:
        return self.record(
            **(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1") | extra)
        )

    def sampled(self, **plan: object) -> str:
        self.start(intent="REPRODUCE")
        self.decide(live=LIVE, intermittent=PLAN | plan)
        return self.issue(snapshot_id="s1")

    async def cancel_while_saving(self, cmd: Act, *replies: Reply) -> None:
        """Cancel the call twice while its image is being written, then let the write finish."""
        self.release.clear()
        call = asyncio.create_task(self.act(cmd, *replies))
        try:
            assert await asyncio.to_thread(self.saving.wait, 10)
            for _ in range(2):
                call.cancel()
                await asyncio.sleep(0.01)
        finally:
            self.release.set()
        with pytest.raises(asyncio.CancelledError):
            await call

    async def act(self, cmd: Act, *replies: Reply) -> tuple[Outcome, list[AttemptRequest]]:
        requests: list[AttemptRequest] = []

        async def attempt(request: AttemptRequest) -> AttemptOutcome:
            requests.append(request)
            reply = replies[min(len(requests), len(replies)) - 1]
            return reply(request) if callable(reply) else reply

        return await execute_batch(cmd, attempt, validate=lambda _: None, env=self.env), requests

    def errors(self, case: str = "C0") -> list[str | None]:
        return [o.error for o in load_run(RUN, env=self.env).observations(case)]

    @property
    def images(self) -> set[str]:
        return {str(p.relative_to(self.env.workspace)) for p in (self.env.runs / RUN).glob("*.png")}


@pytest.fixture
def work(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path)


def reply(
    error: str = "",
    *,
    done: int = 1,
    failure: AttemptFailure | None = None,
    png: bytes = PNG,
    needed: bool = True,
    mismatch: bool = False,
    expired: bool = False,
    counts: dict[str, int] | None = None,
) -> AttemptOutcome:
    result = StepResult(
        not error,
        done,
        SITE + "/orders",
        matched_route="/orders",
        evidence=COUNTS | (counts or {}),
        error=error or None,
        auth_expired=expired,
        check_failed=mismatch or msgspec.UNSET,
    )
    return AttemptOutcome(result, failure, ScreenshotCapture(png, bool(error), needed))


CLEAN = reply(needed=False)
WRONG = reply("Mismatch", done=0, mismatch=True)


async def test_every_image_is_saved_off_the_event_loop(work: Workspace) -> None:
    token = work.sampled()
    outcome, requests = await work.act(Act([CHECK], token), reply(), CLEAN, WRONG)
    assert outcome.result and outcome.result.check_failed is True and len(requests) == 3
    first, second, last = load_run(RUN, env=work.env).observations("C0")
    assert last.last_clean and last.last_clean[0] == second.began.binding.batch and not second.screenshot
    assert {first.screenshot, last.screenshot, last.last_clean[1]} == work.images
    assert sum(work.off_loop) == 3
    assert {p.suffix for p in (work.env.runs / RUN).iterdir()} == {".png", ".jsonl"}


async def test_the_deadline_ends_sampling_and_keeps_the_last_image(work: Workspace) -> None:
    token = work.sampled()

    def slow(_: AttemptRequest) -> AttemptOutcome:
        work.clock += 16_000_000_000
        return CLEAN

    outcome, requests = await work.act(Act([CHECK], token), slow)
    assert outcome.result and outcome.result.ok and len(requests) == 2
    assert [r.live and r.live.flags[-1] for r in requests] == [("#cycle", "1"), ("#cycle", "2")]
    first, last = load_run(RUN, env=work.env).observations("C0")
    assert not first.screenshot and {last.screenshot} == {outcome.result.screenshot_path} == work.images
    assert sum(work.off_loop) == 1


async def test_sampling_stops_at_its_threshold(work: Workspace) -> None:
    token = work.sampled()
    outcome, requests = await work.act(Act([CHECK], token), CLEAN)
    assert outcome.result and outcome.result.ok and work.errors() == [None] * 4
    assert [r.cmd.screenshot for r in requests] == [True, False, False, True]
    assert all(r.sampling and r.cmd.run_id == RUN for r in requests)


@pytest.mark.parametrize(
    ("replies", "recorded"),
    [
        ([reply(needed=False), WRONG], [None, "check_failed"]),
        (
            [reply(needed=False), reply("Late", done=0, failure=AttemptFailure.WAIT_TIMEOUT)],
            [None, "execution"],
        ),
        ([reply("Cut", failure=AttemptFailure.CROPPED)], ["execution"]),
        ([reply()], ["execution"]),
    ],
)
async def test_a_full_disk_never_loses_an_observation(
    work: Workspace, replies: list[AttemptOutcome], recorded: list[str | None]
) -> None:
    token = work.sampled()
    folder = work.env.runs / RUN

    def full(_: AttemptRequest) -> AttemptOutcome:
        folder.chmod(0o500)
        return replies[-1]

    try:
        outcome, _ = await work.act(Act([CHECK], token), *replies[:-1], full)
    finally:
        folder.chmod(0o700)
    assert outcome.result and not outcome.result.ok and outcome.result.error
    assert work.errors() == recorded and not work.images


async def test_a_full_disk_at_the_deadline_fails_the_last_sample(work: Workspace) -> None:
    token = work.sampled()

    def slow(_: AttemptRequest) -> AttemptOutcome:
        work.clock += 31_000_000_000
        (work.env.runs / RUN).chmod(0o500)
        return CLEAN

    try:
        outcome, _ = await work.act(Act([CHECK], token), slow)
    finally:
        (work.env.runs / RUN).chmod(0o700)
    assert outcome.result and "Cannot save the screenshot" in str(outcome.result.error)
    assert work.errors() == ["execution"]


@pytest.mark.parametrize(
    ("ops", "outcome", "recorded"),
    [
        (["goto", "check"], reply("Late", failure=AttemptFailure.WAIT_TIMEOUT), "wait_timeout"),
        (["goto", "check"], reply("Cut", done=2, failure=AttemptFailure.CROPPED), "cropped"),
        (["click", "check"], reply("Cut", done=2, failure=AttemptFailure.CROPPED), "execution"),
        (["goto"], reply("Refused", done=0, failure=AttemptFailure.PREFLIGHT), "preflight"),
        (["click"], reply("Refused", done=0, failure=AttemptFailure.PREFLIGHT), "preflight"),
        (["fill", "click"], reply("Refused", done=0, failure=AttemptFailure.PREFLIGHT), "preflight"),
        (["click", "select"], reply("Refused", done=1, failure=AttemptFailure.PREFLIGHT), "execution"),
        (["click"], reply("Unsafe", done=0, failure=AttemptFailure.SAFETY), "safety"),
        (["goto"], reply("Lost", done=0), "read_interrupted"),
        (["goto"], reply("Sign in", done=0, expired=True), "auth_navigation"),
        (["check"], reply("Sign in", done=0, expired=True), "auth_read"),
        (["click"], reply("Sign in", done=0, expired=True), "auth"),
        (["check", "wait", "check"], reply("Mismatch", mismatch=True, done=2), "check_failed"),
        (["check", "check", "check"], reply("Mismatch", mismatch=True), "partial_check_failed"),
        (["check", "check"], reply("Mismatch", done=0, mismatch=True, png=b""), "check_failed"),
        (
            ["check", "check"],
            reply("Mismatch", done=0, mismatch=True, counts=dict(console=1)),
            "check_failed",
        ),
    ],
)
async def test_the_recorded_error_says_what_may_be_retried(
    work: Workspace, ops: list[str], outcome: AttemptOutcome, recorded: str
) -> None:
    work.start()
    work.decide()
    steps = [msgspec.convert(dict(op=op, target="css:#tax"), Step) for op in ops]
    await work.act(Act(steps, work.issue()), outcome)
    assert work.errors() == [recorded]


async def test_static_validation_keeps_batch_when_runner_has_no_admission(work: Workspace) -> None:
    work.start()
    work.decide()
    cmd = Act([CHECK], work.issue())
    journal = work.env.runs / RUN / "report.jsonl"
    written = journal.read_bytes()

    async def dispatch(_: AttemptRequest) -> AttemptOutcome:
        assert b'"kind":"began"' in journal.read_bytes()[len(written) :]
        return reply()

    def invalid(_: Act) -> str:
        with pytest.raises(BlockingIOError):
            work.issue()
        return "Malformed steps. Correct the request and send the same batch ID."

    with pytest.raises(ValueError, match="Malformed steps"):
        await execute_batch(cmd, dispatch, validate=invalid, env=work.env)
    assert journal.read_bytes() == written
    result = await execute_batch(cmd, dispatch, validate=lambda _: None, env=work.env)
    assert result.result and result.result.ok


@pytest.mark.parametrize(
    ("refused", "recorded"),
    [
        (reply("Unsafe", done=0, failure=AttemptFailure.SAFETY), "safety"),
        (reply("Sign in", done=0, expired=True), "auth"),
        (reply("Stopped", done=0), "execution"),
        (
            msgspec.structs.replace(
                reply("Refused", done=0, failure=AttemptFailure.PREFLIGHT),
                diagnostics=({"kind": "unassigned_http", "status": 500},),
            ),
            "preflight",
        ),
        (
            reply("Download", done=0, failure=AttemptFailure.PREFLIGHT, counts={"unassigned_download": 1}),
            "preflight",
        ),
    ],
)
async def test_unsafe_admission_refusals_still_consume_the_batch(
    work: Workspace, refused: AttemptOutcome, recorded: str
) -> None:
    work.start()
    work.decide(live=LIVE)
    cmd = Act([Step("click", "role:button:Save")], work.issue(snapshot_id="s1"))
    journal = work.env.runs / RUN / "report.jsonl"
    written = journal.read_bytes()

    async def admit(_: AttemptRequest) -> AttemptOutcome:
        assert journal.read_bytes() == written
        with pytest.raises(BlockingIOError):
            work.issue()
        return refused

    async def dispatch(_: AttemptRequest) -> AttemptOutcome:
        raise AssertionError("A refused request cannot dispatch.")

    outcome = await execute_batch(cmd, dispatch, validate=lambda _: None, env=work.env, admit=admit)
    assert outcome.result and not outcome.result.ok and work.errors() == [recorded]
    assert load_run(RUN, env=work.env).observations("C0")[0].diagnostics == refused.diagnostics
    with pytest.raises(ValueError, match="already started"):
        await execute_batch(cmd, dispatch, validate=lambda _: None, env=work.env, admit=admit)
    if recorded in {"auth", "safety"}:
        with pytest.raises(SettingsError, match="requires a stop"):
            work.decide(attempt=2)


async def test_a_refused_live_write_unlocks_while_safety_stops(work: Workspace) -> None:
    work.start(cases=1)
    work.decide(live=LIVE)
    token = work.issue(snapshot_id="s1")
    refused = reply("Refused", done=0, failure=AttemptFailure.PREFLIGHT)
    await work.act(Act([Step("click", "role:button:Save")], token), refused)
    assert work.errors() == ["preflight"]
    work.decide(attempt=2, live=LIVE)
    retry = work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1", snapshot_id="s1")
    unsafe = reply("Unsafe", done=0, failure=AttemptFailure.SAFETY)
    await work.act(Act([Step("click", "role:button:Save")], retry), unsafe)
    assert work.errors() == ["preflight", "safety"]
    with pytest.raises(SettingsError, match="requires a stop"):
        work.decide(attempt=3)


async def test_preflight_allows_immediate_write_without_clearing_read_recovery(work: Workspace) -> None:
    work.start()
    work.decide()
    refused = reply("Refused", done=0, failure=AttemptFailure.PREFLIGHT)
    await work.act(Act([Step("select", "css:#pattern", "A")], work.issue()), refused)
    with pytest.raises(SettingsError, match="Start a new Attempt"):
        work.issue()
    work.decide(attempt=2)
    second = work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1")
    outcome, _ = await work.act(Act([Step("click", "css:#pattern")], second), reply())
    assert outcome.result and outcome.result.ok and work.errors() == ["preflight", None]
    work.decide(attempt=3)
    third = work.record(kind="batch", case="C0", attempt=3, revision="abc", record="item1")
    await work.act(Act([CHECK], third), reply("Late", done=0, failure=AttemptFailure.WAIT_TIMEOUT))
    work.decide(attempt=4)
    fourth = work.record(kind="batch", case="C0", attempt=4, revision="abc", record="item1")
    await work.act(Act([CHECK], fourth), refused)
    work.decide(attempt=5)
    fifth = work.record(kind="batch", case="C0", attempt=5, revision="abc", record="item1")
    with pytest.raises(ValueError, match="read-only Attempt"):
        await work.act(Act([Step("click", "css:#pattern")], fifth), reply())


@pytest.mark.parametrize(
    ("ops", "outcome", "recorded"),
    [
        (["wait", "check"], reply("Lost at step 2", done=1), "read_interrupted"),
        (
            ["wait", "check"],
            reply("Late", done=1, failure=AttemptFailure.WAIT_TIMEOUT, png=b""),
            "read_interrupted",
        ),
        (
            ["wait", "check"],
            reply("HTTP 401 interrupted", done=1, counts=dict(http=1)),
            "read_interrupted",
        ),
        (["click", "check"], reply("HTTP 401 interrupted", done=1, counts=dict(http=1)), "execution"),
        (
            ["wait", "check"],
            reply("Sign-in verification inconclusive", done=0, failure=AttemptFailure.SAFETY),
            "safety",
        ),
    ],
)
async def test_read_only_failures_unlock_while_writes_and_unverified_stay_locked(
    work: Workspace, ops: list[str], outcome: AttemptOutcome, recorded: str
) -> None:
    work.start()
    work.decide()
    steps = [msgspec.convert(dict(op=op, target="css:#tax"), Step) for op in ops]
    await work.act(Act(steps, work.issue()), outcome)
    assert work.errors() == [recorded]
    work.decide(attempt=2)
    if recorded == "read_interrupted":
        token = work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1")
        with pytest.raises(ValueError, match="read-only Attempt"):
            await work.act(Act([Step("click", "css:#save")], token), reply())
        assert (await work.act(Act([CHECK], token), reply()))[0].result
    elif recorded == "execution":
        with pytest.raises(SettingsError, match="Record locked"):
            work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1")


@pytest.mark.parametrize("refused", [True, False])
async def test_only_a_write_that_may_have_run_blocks_a_write_on_a_new_revision(
    work: Workspace, refused: bool
) -> None:
    work.start()
    work.decide()
    click = Step("click", "css:#save")
    first = reply("Refused", done=0, failure=AttemptFailure.PREFLIGHT) if refused else reply()
    await work.act(Act([click], work.issue()), first)
    work.decide(attempt=2)
    token = work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1")
    assert (await work.act(Act([CHECK], token), reply()))[0].result
    work.decide(attempt=3, revision="def")
    token = work.record(kind="batch", case="C0", attempt=3, revision="def", record="item1")
    if refused:
        assert (await work.act(Act([click], token), reply()))[0].result
        assert work.errors() == ["preflight", None, None]
    else:
        with pytest.raises(ValueError, match="No step of this call ran. An action already ran") as caught:
            await work.act(Act([click], token), reply())
        assert "copy the earlier batch.revision exactly" in str(caught.value)
        work.decide(attempt=4)
        token = work.record(kind="batch", case="C0", attempt=4, revision="abc", record="item1")
        assert (await work.act(Act([click], token), reply()))[0].result


async def test_a_refused_batch_says_why_and_never_starts(work: Workspace) -> None:
    async def refuse(token: str, reason: str, step: Step = CHECK) -> None:
        with pytest.raises(ValueError, match="No step of this call ran") as caught:
            await work.act(Act([step], token), lambda _: pytest.fail("started"))
        assert reason in str(caught.value) and str(work.env.workspace) not in str(caught.value)

    work.start()
    work.decide()
    token = work.issue()
    with (work.env.runs / RUN / "report.jsonl").open("rb") as reader:
        fcntl.flock(reader, fcntl.LOCK_SH)
        await refuse(token, "send the same batch")
    env, work.env = work.env, msgspec.structs.replace(work.env, build=lambda: "build2")
    await refuse(token, "Stop and reconnect")
    work.env = env
    finish_run(RUN, env=work.env)
    await refuse(token, "run is finished")
    work.decide(attempt=2)
    await refuse(token, "not the run's latest entry")
    token = work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1")
    assert (await work.act(Act([CHECK], token), reply()))[0].result
    await refuse(token, "already started")
    assert work.errors() == [None]


@pytest.mark.parametrize(
    ("error", "shown"),
    [(ValueError("private"), "steps do not match"), (PermissionError("private"), "Stop. Never replay")],
)
async def test_an_internal_error_before_the_start_stays_private(
    work: Workspace, error: Exception, shown: str
) -> None:
    def fail() -> str:
        raise error

    work.start()
    work.decide()
    token = work.issue()
    work.env = msgspec.structs.replace(work.env, build=fail)
    with pytest.raises(ValueError, match=shown) as caught:
        await work.act(Act([CHECK], token), reply())
    assert "private" not in str(caught.value)
    assert ("No step" in str(caught.value)) == isinstance(error, ValueError)


@pytest.mark.parametrize("assessed", [True, False])
async def test_an_action_is_never_repeated_under_a_reworded_revision(work: Workspace, assessed: bool) -> None:
    click = Step("click", "css:#save")
    work.start()
    work.decide()
    token = work.issue()
    await work.act(Act([click, CHECK], token, screenshot=True), reply(done=2))
    if assessed:
        result = dict(actual="Rule 0", conclusion="match", decisive=True)
        work.record(kind="assessment", case="C0", attempt=1, batch=token, **result)
    work.decide(attempt=2, revision="abc-2")
    again = work.record(kind="batch", case="C0", attempt=2, revision="abc-2", record="item1")
    with pytest.raises(ValueError, match="Never repeat") as caught:
        await work.act(Act([click], again), reply())
    assert ("copy the earlier" in str(caught.value)) != assessed


async def test_a_page_and_a_run_stop_say_what_they_block(work: Workspace) -> None:
    work.start(cases=5)
    shared = dict(kind="fault", attempt=1, cause="list", basis="No list", independent_evidence="Old selector")
    for case in ("C0", "C1", "C2"):
        work.decide(case=case)
        work.record(**shared, case=case, category="automation")
    for refused in (lambda: work.decide(case="C3"), lambda: work.issue(case="C2")):
        with pytest.raises(SettingsError, match="block this case's Page"):
            refused()
    work = Workspace(work.env.workspace / "other")
    work.start(cases=2)
    work.decide()
    work.record(**shared, case="C0", category="safety")
    with pytest.raises(SettingsError, match="stop of the whole run"):
        work.decide(case="C1")


@pytest.mark.parametrize("error", [ValueError("private"), SettingsError("private"), OSError("private")])
async def test_an_error_after_the_start_never_claims_that_nothing_ran(
    work: Workspace, error: Exception
) -> None:
    def fail(_: AttemptRequest) -> AttemptOutcome:
        raise error

    work.start()
    work.decide()
    with pytest.raises(ValueError, match="Stop. Never replay") as caught:
        await work.act(Act([Step("click", "css:#save")], work.issue()), fail)
    assert "No step" not in str(caught.value) and "private" not in str(caught.value)
    work.decide(attempt=2)
    with pytest.raises(SettingsError, match="Record locked"):
        work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1")


@pytest.mark.parametrize("faults", [[], ["independent"], ["unknown", "independent"], ["unknown"]])
async def test_only_an_unknown_fault_keeps_a_refused_case_blocked(work: Workspace, faults: list[str]) -> None:
    work.start(cases=2)
    work.decide()
    refused = reply("Refused", done=0, failure=AttemptFailure.PREFLIGHT)
    await work.act(Act([Step("click", "css:#save")], work.issue()), refused)
    for category in faults:
        work.record(kind="fault", case="C0", attempt=1, category=category, cause="ref", basis="Refused")
    if faults:
        blocked = faults == ["unknown"]
        with pytest.raises(SettingsError, match="blocks this case" if blocked else "Record a new decision"):
            work.issue()
    if faults == ["unknown"]:
        with pytest.raises(SettingsError, match="blocks this case .* Other cases may continue"):
            work.decide(attempt=2)
    else:
        work.decide(attempt=2)
        work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1")
    work.decide(case="C1", expected="Rule 1")


async def test_a_decision_revision_is_checked_only_when_recorded(work: Workspace) -> None:
    work.start()
    with pytest.raises(SettingsError, match="Invalid decision.revision"):
        work.decide(revision="build 1 2")
    work.decide(revision="")
    work.decide(attempt=2, revision="old-text")
    saved = work.env.runs / RUN / "report.jsonl"
    saved.write_text(saved.read_text().replace("old-text", "old text"))
    assert not read_report(RUN, env=work.env).interrupted


@pytest.mark.parametrize("rule", ["Current", "Suggestion", "Prerequisite"])
async def test_a_write_in_a_read_only_attempt_says_why_and_leaves_the_batch_usable(
    work: Workspace, rule: str
) -> None:
    work.start()
    work.decide()
    timed_out = reply("Late", done=0, failure=AttemptFailure.WAIT_TIMEOUT)
    if rule == "Current":
        await work.act(Act([CHECK], work.issue()), timed_out)
    work.decide(attempt=2, rule=rule)
    token = work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1")
    with pytest.raises(ValueError, match="read-only Attempt") as caught:
        await work.act(Act([CHECK, Step("click", "css:#private")], token), reply())
    assert "private" not in str(caught.value) and "Invalid batch" not in str(caught.value)
    outcome, _ = await work.act(Act([CHECK], token), reply())
    assert outcome.result and outcome.result.ok and work.errors()[-1] is None


async def test_a_live_safety_failure_stops_the_run(work: Workspace) -> None:
    token = work.sampled()
    unsafe = reply("Unsafe", done=0, failure=AttemptFailure.SAFETY, needed=False)
    _, requests = await work.act(Act([CHECK], token), CLEAN, unsafe)
    assert len(requests) == 2 and work.errors() == [None, "safety"]
    last = load_run(RUN, env=work.env).observations("C0")[-1]
    assert not last.screenshot and not last.live_checked and last.last_clean
    with pytest.raises(SettingsError, match="requires a stop"):
        work.decide(attempt=3)


async def test_cancelling_admission_keeps_the_batch_locked_without_dispatch(work: Workspace) -> None:
    work.start()
    work.decide()
    token = work.issue()
    command = Act([Step("click", "css:#save")], token)
    inside = asyncio.Event()

    async def admit(request: AttemptRequest) -> AttemptRequest:
        inside.set()
        await asyncio.Event().wait()
        return request

    async def dispatch(_: AttemptRequest) -> AttemptOutcome:
        pytest.fail("The pending admission must not dispatch a step.")

    call = asyncio.create_task(
        execute_batch(command, dispatch, admit=admit, validate=lambda _: None, env=work.env)
    )
    await asyncio.wait_for(inside.wait(), timeout=5)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert "Uncertain action on item1" in read_report(RUN, env=work.env).text
    with pytest.raises(ValueError, match="This batch already started"):
        await execute_batch(command, dispatch, validate=lambda _: None, env=work.env)


async def test_cancelling_while_an_image_saves_keeps_the_safety_stop(work: Workspace) -> None:
    token = work.sampled()
    unsafe = reply("Unsafe", done=0, failure=AttemptFailure.SAFETY, needed=False)
    await work.cancel_while_saving(Act([CHECK], token), CLEAN, unsafe)
    assert work.errors() == [None, "safety"]
    last = load_run(RUN, env=work.env).observations("C0")[-1]
    assert last.last_clean and {last.last_clean[1]} == work.images
    assert work.env.image_bytes(last.last_clean[1]) == len(PNG)
    with pytest.raises(SettingsError, match="requires a stop"):
        work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item2")


@pytest.mark.parametrize("needed", [True, False], ids=["immediate", "deferred"])
async def test_cancelling_while_an_image_saves_keeps_the_observation(work: Workspace, needed: bool) -> None:
    token = work.sampled(threshold=2)
    replies = [reply()] if needed else [CLEAN, CLEAN]
    await work.cancel_while_saving(Act([CHECK], token), *replies)
    assert work.errors() == [None] * len(replies)
    assert {load_run(RUN, env=work.env).observations("C0")[-1].screenshot} == work.images
    assert "Uncertain action" not in read_report(RUN, env=work.env).text


async def test_an_image_that_cannot_be_scheduled_keeps_the_safety_stop(work: Workspace) -> None:
    token = work.sampled()

    def unsafe(_: AttemptRequest) -> AttemptOutcome:
        loop = asyncio.get_running_loop()
        stopped = ThreadPoolExecutor()
        stopped.shutdown()
        loop.set_default_executor(stopped)
        return reply("Unsafe", done=0, failure=AttemptFailure.SAFETY)

    outcome, _ = await work.act(Act([CHECK], token), CLEAN, unsafe)
    assert outcome.result and outcome.result.error == "Unsafe"
    assert work.errors() == [None, "safety"] and not work.images
    with pytest.raises(SettingsError, match="requires a stop"):
        work.decide(attempt=3)


def grouped(work: Workspace) -> Act:
    work.start(cases=3, protected=True)
    live = LIVE | ROW | dict(release=["#build", "abc"])
    work.decide(live=live, source="User this run")
    return group(work)


def group(work: Workspace) -> Act:
    targets = [f"css:#rule{i}" for i in range(3)]
    items = [
        dict(case=f"C{i}", attempt=1, expected=f"Rule {i}", target=t, value="visible")
        | dict(authorized=True, independent=True)
        for i, t in enumerate(targets)
    ]
    batch = dict(case="C0", attempt=1, revision="abc", record="item1", snapshot_id="s1", row="s1:e2")
    token = work.record(kind="checks", batch=batch, items=items)
    steps = [Step("check", t, "visible", "e2") for t in targets]
    return Act(steps, token, screenshot=True, snapshot_id="s1")


async def test_grouped_checks_record_each_case_and_continue_after_a_mismatch(work: Workspace) -> None:
    outcome, requests = await work.act(grouped(work), reply(), WRONG, reply())
    result = outcome.result
    assert result and isinstance(result.checks, tuple) and result.unattempted == ()
    assert [(c.case, c.error) for c in result.checks] == [("C0", None), ("C1", "check_failed"), ("C2", None)]
    assert len({c.batch for c in result.checks}) == 3 and result.error == "Mismatch"
    assert [r.cmd.steps[0].target for r in requests] == ["css:#rule0", "css:#rule1", "css:#rule2"]
    assert [work.errors(f"C{i}") for i in range(3)] == [[None], ["check_failed"], [None]]


@pytest.mark.parametrize(
    ("first", "error"),
    [
        (reply(counts=dict(console=1)), "passive activity"),
        (reply("Gone", done=0, failure=AttemptFailure.PREREQUISITE), "prerequisite"),
        (reply("Mismatch", done=0, mismatch=True, png=b""), "missing evidence"),
    ],
)
async def test_grouped_checks_stop_without_complete_evidence(
    work: Workspace, first: AttemptOutcome, error: str
) -> None:
    outcome, requests = await work.act(grouped(work), first)
    assert outcome.result and isinstance(outcome.result.checks, tuple) and len(requests) == 1
    assert [c.error for c in outcome.result.checks] == [error]
    assert outcome.result.unattempted == ("C1", "C2") and work.errors("C1") == []


async def test_grouped_checks_stop_at_the_deadline(work: Workspace) -> None:
    def slow(_: AttemptRequest) -> AttemptOutcome:
        work.clock += 30_000_000_000
        return reply()

    outcome, requests = await work.act(grouped(work), slow)
    assert outcome.result and "deadline" in str(outcome.result.error) and len(requests) == 1
    assert outcome.result.unattempted == ("C1", "C2")


@pytest.mark.parametrize(
    "change",
    [
        dict(target="css:#other"),
        dict(value="hidden"),
        dict(scope="e3"),
        dict(op="click"),
    ],
)
async def test_grouped_checks_must_match_their_saved_digests(work: Workspace, change: dict[str, str]) -> None:
    cmd = grouped(work)
    cmd.steps[1] = msgspec.structs.replace(cmd.steps[1], **change)
    with pytest.raises(ValueError, match="Invalid batch"):
        await work.act(cmd, reply())
    with pytest.raises(ValueError, match="Invalid batch"):
        await work.act(msgspec.structs.replace(cmd, steps=cmd.steps[:2]), reply())
    with pytest.raises(ValueError, match="not the run's latest entry"):
        await work.act(msgspec.structs.replace(cmd, run_id="b.0000000000ff.trial"), reply())
    assert work.errors() == [] and "Uncertain action" not in read_report(RUN, env=work.env).text


async def test_a_replaced_group_names_its_next_step(work: Workspace) -> None:
    first = grouped(work)
    second = group(work)
    for cmd, reason in ((first, "not the run's latest entry"), (second, "Start a new Attempt")):
        with pytest.raises(ValueError, match=reason):
            await work.act(cmd, reply())
    assert work.errors() == []


@pytest.mark.parametrize("fragment", [b"", b'["trial",'])
async def test_only_an_unlocked_empty_start_releases_unrecorded_actions(
    work: Workspace, fragment: bytes
) -> None:
    runs = work.env.runs
    runs.mkdir(mode=0o700)
    (runs / RUN).mkdir(mode=0o700)
    journal, marker = runs / RUN / "report.jsonl", runs / f".active-{RUN}"
    journal.touch(mode=0o600)
    marker.touch(mode=0o600)
    click = Act([Step("click", "css:#save")])
    with journal.open("wb") as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)
        with pytest.raises(ValueError, match="Active run"):
            await work.act(click, reply())
        assert marker.exists()
        writer.write(fragment)
    if fragment:
        with pytest.raises(ValueError, match="Active run"):
            await work.act(click, reply())
        with pytest.raises(SettingsError, match="Invalid saved entry"):
            finish_run(RUN, env=work.env)
        assert marker.exists()
    else:
        assert (await work.act(click, reply()))[0].result
        assert not marker.exists()
    assert journal.read_bytes() == fragment


async def test_an_incomplete_run_scan_refuses_unrecorded_actions(work: Workspace) -> None:
    work.env.runs.mkdir(mode=0o700)
    (work.env.runs / "past").mkdir()
    ticks = count(step=60_000_000_000)
    work.env = msgspec.structs.replace(work.env, monotonic_ns=lambda: next(ticks))
    with pytest.raises(SettingsError, match="timed out.*[Rr]etry"):
        await work.act(Act([Step("click", "css:#save")]), reply())


async def test_an_active_run_blocks_unrecorded_actions_but_not_reads(work: Workspace) -> None:
    work.env.runs.mkdir(mode=0o700)
    for i in range(4096):
        (work.env.runs / str(i)).mkdir()
    work.start()
    click = Act([Step("click", "css:#save")])
    with pytest.raises(ValueError, match="Active run"):
        await work.act(click, reply())
    outcome, requests = await work.act(Act([CHECK]), reply())
    assert outcome.result and outcome.result.ok and requests == [AttemptRequest(Act([CHECK]))]
    assert Path(str(outcome.result.screenshot_path)).parent.name == "local"
    finish_run(RUN, env=work.env)
    assert (await work.act(click, reply()))[0].result


async def test_a_batch_runs_once_and_only_while_its_run_is_active(work: Workspace) -> None:
    work.start()
    work.decide()
    token = work.issue()
    for wrong in ("b.trial", "b.00000000000g.trial", "b.000000000009.trial", "b.000000000001.other"):
        with pytest.raises(ValueError, match="Invalid batch"):
            await work.act(Act([CHECK], wrong), reply())
    finish_run(RUN, env=work.env)
    with pytest.raises(ValueError, match="Invalid batch"):
        await work.act(Act([CHECK], token), reply())
    assert work.errors() == []
    work.decide(attempt=2)
    token = work.record(kind="batch", case="C0", attempt=2, revision="abc", record="item1")
    assert (await work.act(Act([CHECK], token), reply()))[0].result
    with pytest.raises(ValueError, match="Invalid batch"):
        await work.act(Act([CHECK], token), reply())
    assert work.errors() == [None]


async def test_an_attempt_rechecks_preparation_approval_at_dispatch(work: Workspace) -> None:
    work.config = WorkspaceConfig(App(SITE), standing_approval=GRANT)
    work.start()
    change = dict(record="item1", designation="user", button="Hold", effects=["save"], after="Held")
    live = LIVE | ROW | dict(prepare=change | dict(cleanup="manual"))
    work.decide(rule="Preparation", expected="Held", live=live)
    token = work.issue(snapshot_id="s1", row="s1:e2")
    click = Act([Step("click", "role:button:Hold", scope="s1:e2")], token)

    def dispatch(request: AttemptRequest) -> AttemptOutcome:
        request.verify_preparation()
        work.config = WorkspaceConfig(App(SITE))
        with pytest.raises(SettingsError, match="Personal approval required"):
            request.verify_preparation()
        return reply("Refused", done=0, failure=AttemptFailure.PREREQUISITE)

    outcome, _ = await work.act(click, dispatch)
    assert outcome.result and work.errors() == ["prerequisite"]


async def test_a_request_without_a_live_binding_cannot_approve_preparation(work: Workspace) -> None:
    def dispatch(request: AttemptRequest) -> AttemptOutcome:
        with pytest.raises(ValueError, match="No live preparation"):
            request.verify_preparation()
        return reply()

    assert (await work.act(Act([CHECK]), dispatch))[0].result


async def test_invalid_plain_run_never_starts_or_saves(work: Workspace) -> None:
    def unexpected(_: AttemptRequest) -> AttemptOutcome:
        pytest.fail("Started an invalid run")

    with pytest.raises(SettingsError, match="Invalid run"):
        await work.act(Act([CHECK], "../escape", screenshot=True), unexpected)
    assert not work.env.runs.exists()


async def test_raw_console_save_handles_bounds_unsafe_stops_symlinks_and_cancellation(
    work: Workspace, tmp_path: Path
) -> None:
    import stat

    entry = RawConsoleEntry(
        "console", 123, "page load", "error", "X" * 9000, "https://a.example.test/app.js", 7, 2
    )
    work.start()
    work.decide()
    token = work.issue()
    with_raw = msgspec.structs.replace(reply(counts=dict(console=1)), raw_console=(entry,))
    await work.cancel_while_saving(Act([CHECK], token, screenshot=True), with_raw)
    obs = load_run(RUN, env=work.env).observations("C0")[-1]
    raw_path = work.env.runs / RUN / "console-raw.jsonl"
    assert obs.raw_console is True and stat.S_IMODE(raw_path.stat().st_mode) == 0o600
    saved = msgspec.json.decode(raw_path.read_text().splitlines()[0])
    assert saved["batch"] == token and len(saved["text"]) == 8192 and saved["line"] == 7

    # Symlink target is refused without losing the observation.
    raw_path.unlink()
    outside = tmp_path / "outside.jsonl"
    outside.write_text("")
    raw_path.symlink_to(outside)
    work.decide(attempt=2)
    linked_token = work.issue(attempt=2)
    await work.act(Act([CHECK], linked_token, screenshot=True), with_raw)
    second = load_run(RUN, env=work.env).observations("C0")[-1]
    assert second.error is None and second.raw_console is False and outside.read_text() == ""

    # Unsafe stop writes no raw entries.
    raw_path.unlink()
    work.decide(attempt=3)
    unsafe_token = work.issue(attempt=3)
    expired = msgspec.structs.replace(reply("Signed out", expired=True), raw_console=(entry,))
    await work.act(Act([CHECK], unsafe_token), expired)
    assert not raw_path.exists() and load_run(RUN, env=work.env).observations("C0")[-1].raw_console is False


async def test_cancel_during_api_cleanup_records_the_safety_stop(work: Workspace) -> None:
    work.start(api=dict(method="PATCH", path="/orders", status=200))
    work.decide(live=LIVE, expected="API PATCH /orders 200")
    token = work.issue(snapshot_id="s1", verify_api=True)
    unsafe = reply("Unsafe", done=1, failure=AttemptFailure.SAFETY)
    with pytest.raises(asyncio.CancelledError):
        await work.act(Act([Step("click", "s1:e1")], token), msgspec.structs.replace(unsafe, cancelled=True))
    assert work.errors() == ["safety"]
    with pytest.raises(SettingsError, match="requires a stop"):
        work.issue(record="item2")
