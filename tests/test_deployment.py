import re
from pathlib import Path

import pytest

from dokimos.core.build import running_build
from dokimos.core.models import MacroStep as Step
from dokimos.store import db
from dokimos.surface.cli import main
from test_browser_session import HOME, Harness
from test_browser_session import browser as browser
from test_report import record, start

pytestmark = pytest.mark.asyncio(loop_scope="module")
CONDITIONS = "Viewer in North, eligible row"
DECISION = dict(
    kind="decision",
    rule="Current",
    verified=True,
    authorized=True,
    source="AC1",
    note="Viewer checked",
    conditions=CONDITIONS,
    checkpoint="Items",
    expected="Open visible",
)
READ = Step("check", "role:button:Open", "visible")


def report(capsys: pytest.CaptureFixture[str], run: str) -> str:
    capsys.readouterr()
    assert main(argv=["report", run]) == 0
    return capsys.readouterr().out


def issue(
    capsys: pytest.CaptureFixture[str],
    run: str,
    case: str,
    revision: str,
    attempt: int = 1,
    **changes: object,
) -> str:
    key = dict(case=case, attempt=attempt)
    assert record(DECISION | key | changes, run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", **key, record=case, revision=revision), run) == 0
    return capsys.readouterr().out.strip()


async def test_ungraded_prerequisite_does_not_revise_completed_work(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "pending"
    await browser.reset(reload_auth=False)
    assert record(start("run"), run) == 0
    await check(browser, capsys, (run, "C0", 1), "A", steps=[HOME, READ])
    assert "## C0 PASS" in report(capsys, run)
    pending = issue(capsys, run, "C1", "pending", rule="Prerequisite", verified=False)
    assert (await browser.act([READ], pending)).ok
    current = report(capsys, run)
    journal = Path(".dokimos/runs", run, "report.jsonl")
    journal.write_text(re.sub(r',"started_ms":\d+', "", journal.read_text()))
    assert "PASS 0 · FAIL 0 · BLOCKED 2" in report(capsys, run)
    assert "PASS 1 · FAIL 0 · BLOCKED 1" in current


def scope(dependencies: dict[str, list[str]], **fields: object) -> dict[str, object]:
    cases = [
        dict(
            id=case,
            intent="CHECK BEHAVIOR",
            criteria=["AC1"],
            pages=["/items"],
            prerequisites=["Viewer"],
            dependencies=parts,
        )
        | fields
        for case, parts in dependencies.items()
    ]
    return start() | dict(cases=cases, selected=list(dependencies))


def release(browser: Harness, component: str, revision: str, **fields: object) -> dict[str, object]:
    return (
        dict(
            component=component,
            revision=revision,
            source="visible",
            environment=browser.cfg.app.base_url,
            observed_ms=db.now_ms(),
            correction="",
        )
        | fields
    )


async def check(
    browser: Harness,
    capsys: pytest.CaptureFixture[str],
    key: tuple[str, str, int],
    revision: str,
    *,
    steps: list[Step] | None = None,
    fail: bool = False,
    **changes: object,
) -> None:
    run, case, attempt = key
    token = issue(capsys, run, case, revision, attempt, **changes)
    result = await browser.act(steps or [READ], token, screenshot=True)
    assert result.ok != fail
    assert (
        record(
            dict(
                kind="assessment",
                case=case,
                attempt=attempt,
                batch=token,
                actual="Missing" if fail else "Visible",
                conclusion="contradiction" if fail else "match",
                decisive=True,
            ),
            run,
        )
        == 0
    )


async def test_backend_changes_after_twelve_of_twenty(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "partial"
    await browser.reset(reload_auth=False)
    assert (await browser.act([Step("goto", "/shell")])).ok
    components = [["web"]] * 4 + [["api"]] * 4 + [["web", "api"]] * 2 + [["api"], ["auth"]] + [["web"]] * 8
    dependencies = {f"C{i}": parts for i, parts in enumerate(components)}
    assert record(scope(dependencies), run) == 0
    baseline = [release(browser, part, "A") for part in ("web", "api", "auth")]
    assert record(dict(kind="deployment", reason="start", components=baseline), run) == 0
    click = Step("click", "role:button:Open")
    refused = await browser.act([Step("click", "e1")], issue(capsys, run, "C9", "A"))
    assert not refused.ok and refused.steps_completed == 0
    for i in range(12):
        steps = [click, READ] if i == 10 else None
        await check(browser, capsys, (run, f"C{i}", 2 if i == 9 else 1), "A", steps=steps)
    assert "PASS 12 · FAIL 0 · BLOCKED 8" in report(capsys, run)
    after = [release(browser, "web", "A"), release(browser, "api", "B", source="history")]
    confirmed = {
        case: dict(source="user", observed_ms=db.now_ms(), conditions=CONDITIONS) for case in dependencies
    }
    confirmed["C3"]["conditions"] = "Dispatcher"
    assert record(dict(kind="deployment", reason="change", components=after, checked=confirmed), run) == 0
    changed = report(capsys, run)
    assert "PASS 3 · FAIL 0 · BLOCKED 17" in changed
    assert re.findall(r"Deployment (C\d+) · retained", changed) == ["C0", "C1", "C2"]
    repeat = ["C3", "C4", "C5", "C6", "C7", "C8", "C9"]
    assert re.findall(r"Deployment (C\d+) · recheck", changed) == repeat
    assert re.findall(r"Deployment (C\d+) · blocked", changed) == ["C10", "C11"]
    for case in repeat:
        await check(browser, capsys, (run, case, 3), "A" if dependencies[case][0] == "web" else "B")
    done = report(capsys, run)
    assert re.findall(r"Deployment (C\d+) · repeated", done) == repeat
    assert "PASS 10 · FAIL 0 · BLOCKED 10" in done
    token = issue(capsys, run, "C10", "B", 2)
    with pytest.raises(ValueError, match="Invalid batch"):
        await browser.act([click], token)
    assert await browser.page.evaluate("hits") == 1


async def test_rollback_and_rechecking_under_original_failure_conditions(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "verify"
    await browser.reset(reload_auth=False)
    assert (await browser.act([HOME])).ok
    assert record(scope({"C0": ["web", "api"], "C1": ["web"]}, intent="VERIFY FIX"), run) == 0

    def deploy(ui: str, api: str, reason: str = "change") -> None:
        parts = [
            release(browser, component, version, correction="TEST-1", source="user")
            for component, version in (("web", ui), ("api", api))
        ]
        checked = {"C1": dict(source="visible", observed_ms=db.now_ms(), conditions=CONDITIONS)}
        assert record(dict(kind="deployment", reason=reason, components=parts, checked=checked), run) == 0

    deploy("a", "A", "start")
    await browser.page.add_style_tag(content="button {display:none}")
    await check(browser, capsys, (run, "C0", 1), "a", fail=True, deployment_fix="TEST-1")
    assert (await browser.act([HOME])).ok
    await check(browser, capsys, (run, "C0", 2), "a", deployment_fix="TEST-1")
    assert "Ticket verdict FAIL" in report(capsys, run)
    deploy("a", "B")
    await check(browser, capsys, (run, "C0", 3), "a", conditions="Dispatcher", deployment_fix="TEST-1")
    assert "## C0 BLOCKED" in report(capsys, run)
    await check(browser, capsys, (run, "C0", 4), "a", deployment_fix="TEST-1")
    text = report(capsys, run)
    assert "Ticket verdict BLOCKED" in text and "## C0 PASS" in text
    assert "C0 Attempt 1 · web=a,api=A · FAIL" in text and "C0 Attempt 4 · web=a,api=B · PASS" in text
    await check(browser, capsys, (run, "C1", 1), "a", deployment_fix="TEST-1")
    assert "Ticket verdict PASS" in report(capsys, run)
    deploy("a", "A", "resume")
    rolled_back = report(capsys, run)
    assert "Ticket verdict FAIL" in rolled_back and "## C1 PASS" in rolled_back
    deploy("a", "B")
    assert "## C0 BLOCKED" in report(capsys, run)


async def test_partial_rollout_and_stale_proof_block_actions_until_user_confirmation(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "proof"
    await browser.reset(reload_auth=False)
    assert (await browser.act([HOME])).ok
    assert record(scope({"C0": ["web", "api"]}, intent="UNCONFIRMED", fix_components=["api"]), run) == 0
    active = dict(deployment_fix="TEST-1", confirmed_intent="VERIFY FIX")
    start_ui = release(browser, "web", "ui")
    active_api = release(browser, "api", "B", correction="TEST-1")
    bad: list[list[dict[str, object]]] = [
        [],
        [{}, dict(revision="A")],
        [dict(environment="https://other.example.test")],
        [dict(correction="OTHER")],
        [dict(revision=running_build())],
        [dict(observed_ms=2**62)],
        [dict(observed_ms=0)],
        [dict(revision="pending")],
    ]
    for i, proofs in enumerate(bad, 1):
        components = [
            release(browser, "web", "ui"),
            *(active_api | dict(observed_ms=db.now_ms()) | proof for proof in proofs),
        ]
        assert record(dict(kind="deployment", reason="resume", components=components), run) == 0
        assert record(DECISION | dict(case="C0", attempt=i, **active), run) == 0
        assert record(dict(kind="batch", case="C0", attempt=i, record="C0", revision="ui"), run) == 1
    user = release(browser, "api", "B", correction="TEST-1", source="user")
    parts = [release(browser, "web", "ui"), user]
    assert record(dict(kind="deployment", reason="resume", components=parts), run) == 0
    assert record(dict(kind="batch", case="C0", attempt=8, record="C0", revision="ui"), run) == 1
    await check(browser, capsys, (run, "C0", 9), "ui", deployment_fix="TEST-1", confirmed_intent="VERIFY FIX")
    assert "Ticket verdict PASS" in report(capsys, run)
    known = dict(source="user", observed_ms=db.now_ms(), conditions=CONDITIONS)
    assert (
        record(
            dict(
                kind="deployment", reason="resume", components=[start_ui, active_api], checked={"C0": known}
            ),
            run,
        )
        == 0
    )
    assert "Ticket verdict BLOCKED" in report(capsys, run)
    pending = [release(browser, part, "B", correction="unknown") for part in ("web", "api")]
    assert record(dict(kind="deployment", reason="change", components=pending), run) == 0
    assert (
        record(
            DECISION | dict(case="C0", attempt=10, confirmed_intent="VERIFY FIX", deployment_fix="unknown"),
            run,
        )
        == 0
    )
    assert record(dict(kind="batch", case="C0", attempt=10, record="C0", revision="B"), run) == 1


async def test_unlinked_dependency_and_replay_cannot_bypass_changed_revision(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "alias"
    await browser.reset(reload_auth=False)
    assert (await browser.act([Step("goto", "/shell")])).ok
    assert record(scope({"C0": ["api"], "C1": ["api"], "C2": []}), run) == 0
    assert (
        record(dict(kind="deployment", reason="start", components=[release(browser, "api", "A")]), run) == 0
    )
    click = Step("click", "role:button:Open")
    await check(browser, capsys, (run, "C0", 1), "A", steps=[click, READ])
    assert (
        record(dict(kind="deployment", reason="change", components=[release(browser, "api", "B")]), run) == 0
    )
    assert record(DECISION | dict(case="C2", attempt=1), run) == 0
    assert record(dict(kind="batch", case="C2", attempt=1, revision="B", record="C2"), run) == 1
    assert record(DECISION | dict(case="C1", attempt=1), run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", case="C1", attempt=1, revision="B", record="C0"), run) == 0
    token = capsys.readouterr().out.strip()
    with pytest.raises(ValueError, match="Invalid batch"):
        await browser.act([click], token)
    assert await browser.page.evaluate("hits") == 1


async def test_unchanged_correction_component_cannot_clear_a_failure(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "wrong-fix"
    await browser.reset(reload_auth=False)
    assert (await browser.act([HOME])).ok
    assert record(scope({"C0": ["web", "api"]}, intent="VERIFY FIX", fix_components=["api"]), run) == 0
    for attempt, (web, api) in enumerate((("a", "A"), ("b", "A"), ("b", "B")), 1):
        components = [release(browser, "web", web), release(browser, "api", api, correction="TEST-1")]
        assert (
            record(
                dict(kind="deployment", reason="start" if attempt == 1 else "change", components=components),
                run,
            )
            == 0
        )
        if attempt == 1:
            await browser.page.add_style_tag(content="button {display:none}")
        else:
            assert (await browser.act([HOME])).ok
        await check(browser, capsys, (run, "C0", attempt), web, fail=attempt == 1, deployment_fix="TEST-1")
        text = report(capsys, run)
        assert ("Ticket verdict PASS" in text) == (api == "B")
