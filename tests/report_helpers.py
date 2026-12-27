import json
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from dokimos.browser.shared.protocol import Reply
from dokimos.core.models import Act, MacroStep, Outcome, Snapshot
from dokimos.surface.cli import main


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").touch()


def start(command: str = "test", page: str = "/items") -> dict[str, object]:
    ids = [f"C{i}" for i in range(20)]
    return dict(
        kind="start",
        command=command,
        ticket="TEST-1",
        criteria=["AC1"],
        pages=[page],
        cases=[
            dict(id=i, intent="CHECK BEHAVIOR", criteria=["AC1"], pages=[page], prerequisites=["Viewer"])
            for i in ids
        ],
        selected=ids if command == "test" else ids[:2],
    )


def record(event: object, run: str = "trial") -> int:
    return main(argv=["report", run, "--record", json.dumps(event)])


def issue(
    capsys: pytest.CaptureFixture[str],
    case: str = "C0",
    *,
    attempt: int = 1,
    run: str = "trial",
    expected: str = "Open visible",
    revision: str = "abc",
    **changes: object,
) -> str:
    key = dict(case=case, attempt=attempt)
    decision = dict(
        kind="decision",
        **key,
        note="Viewer confirmed",
        authorized=True,
        verified=True,
        source="User",
        rule="Current",
        expected=expected,
    )
    assert record(decision | changes, run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", **key, revision=revision, record="item1"), run) == 0
    return capsys.readouterr().out.strip()


async def recovered_transition(
    execute: Callable[[Act | Snapshot], Awaitable[Outcome | Reply]], capsys: pytest.CaptureFixture[str]
) -> None:
    from synthetic_app import snapshot_id_of

    run = "recover-trip"
    case = dict(
        id="C0",
        intent="CHECK BEHAVIOR",
        criteria=["AC1"],
        pages=["/items/:id"],
        prerequisites=["Viewer"],
        transition=True,
    )
    fixture = """() => { window.visits=0; document.body.innerHTML = `
        <section id="list"><input type="search" aria-label="Filter"><p>Order 24</p>
        <button onclick="visits++;list.hidden=true;away.hidden=false;
          history.pushState({},'', '/away')">Leave</button></section>
        <button id="away" hidden onclick="list.hidden=false;away.hidden=true;history.back()">Return</button>
          ` }"""
    search = "role:searchbox:Filter"
    setup = [MacroStep("goto", "/items/1"), MacroStep("eval", value=fixture), MacroStep("fill", search, "24")]
    assert record(start("run", "/items/:id") | dict(cases=[case], selected=["C0"]), run) == 0
    prepare = issue(capsys, run=run, expected="Filter by order number")
    ready = (await execute(Act(setup, prepare, snapshot=True))).result
    assert ready and ready.ok
    expected = "Filter and Order 24 remain on return"

    def batch() -> str:
        assert record(dict(kind="batch", case="C0", attempt=2, revision="abc", record="item1"), run) == 0
        return capsys.readouterr().out.strip()

    checks = [MacroStep("check", search, "retained"), MacroStep("check", "text:Order 24", "visible")]
    first = issue(capsys, run=run, attempt=2, expected=expected)
    before = (await execute(Act(checks, first, screenshot=True))).result
    assert before and before.ok and before.screenshot_path, before and before.error

    leave = batch()
    journal = Path(f".dokimos/runs/{run}/report.jsonl")
    written = journal.read_bytes()
    tree = (await execute(Snapshot())).text
    unlisted = MacroStep("click", f"{snapshot_id_of(tree)}:e999")
    refused = (await execute(Act([unlisted], leave))).result
    assert refused and not refused.ok and refused.steps_completed == 0
    assert "Unlisted" in str(refused.error)
    assert journal.read_bytes() == written
    for label, token in (("Leave", leave), ("Return", None)):
        moved = (await execute(Act([MacroStep("click", "text:" + label)], token or batch()))).result
        assert moved and moved.ok, moved and moved.error
    repeated = await execute(Act([MacroStep("click", "text:Leave")], leave))
    assert not repeated.result and "already started" in str(repeated.error)
    last = batch()
    after = (await execute(Act(checks, last, screenshot=True))).result
    assert after and after.ok and after.screenshot_path and after.screenshot_path != before.screenshot_path
    claim = dict(kind="assessment", case="C0", attempt=2, batch=last, actual=expected)
    assert record(claim | dict(attempt=3, conclusion="match", decisive=True), run) == 1
    assert "assessment.attempt" in capsys.readouterr().err
    assert record(claim | dict(batch=last[1:], conclusion="match", decisive=True), run) == 1
    error = capsys.readouterr().err
    assert "assessment.batch" in error and "copy" in error.lower() and last[1:] not in error
    assert record(claim | dict(conclusion="match", decisive=True), run) == 0
    assert record(claim | dict(conclusion="match", decisive=True), run) == 1
    assert "already assessed" in capsys.readouterr().err
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert "## C0 PASS" in report and "2 captures" in report and "Uncertain action" not in report


def decision(case: str, attempt: int = 1) -> dict[str, object]:
    return dict(
        kind="decision",
        case=case,
        attempt=attempt,
        note="Read list",
        rule="Current",
        authorized=True,
        verified=True,
        source="AC1",
        expected="Open visible",
    )


async def api_click(
    execute: Callable[[Act | Snapshot], Awaitable[Outcome | Reply]],
    capsys: pytest.CaptureFixture[str],
    action: str,
    *,
    status: int = 200,
) -> str:
    from browser_harness import ref
    from synthetic_app import snapshot_id_of

    case = dict(
        id="C0",
        intent="CHECK BEHAVIOR",
        criteria=["AC1"],
        pages=["/items/:id"],
        prerequisites=["Viewer"],
        api=dict(method="PATCH", path="/orders/:id", status=status),
    )
    fixture = (
        """()=>{document.body.innerHTML = '<button>Save</button>';
        document.querySelector('button').onclick = () => {
            function send(path='/orders/1'){fetch(path,{method:'PATCH', body:'fixture-private'})}
        """
        + action
        + "}}"
    )
    opened = (
        await execute(Act([MacroStep("goto", "/items/1"), MacroStep("eval", value=fixture)], "trial"))
    ).result
    assert opened and opened.ok
    tree = (await execute(Snapshot())).text
    assert record(start("run", "/items/:id") | dict(cases=[case], selected=["C0"])) == 0
    key = dict(case="C0", attempt=1)
    assert (
        record(
            dict(
                kind="decision",
                **key,
                note="Confirmed",
                authorized=True,
                verified=True,
                source="User",
                rule="Current",
                expected=f"API PATCH /orders/:id {status}",
            )
        )
        == 0
    )
    capsys.readouterr()
    assert (
        record(
            dict(
                kind="batch",
                **key,
                revision="abc",
                record="item1",
                verify_api=True,
                snapshot_id=snapshot_id_of(tree),
            )
        )
        == 0
    )
    token = capsys.readouterr().out.strip()
    outcome = await execute(Act([MacroStep("click", ref(tree, "button Save"))], token, screenshot=True))
    assert outcome.result and outcome.result.ok, outcome
    assert (
        record(dict(kind="assessment", **key, batch=token, actual="Saved", decisive=True, conclusion="match"))
        == 0
    )
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "fixture-private" not in text
    return text
