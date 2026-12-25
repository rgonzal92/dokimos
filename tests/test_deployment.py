import re

import pytest

from dokimos.core.models import MacroStep as Step
from dokimos.store import db
from dokimos.surface.cli import main
from report_helpers import record, start
from test_browser_session import Harness
from test_browser_session import browser as browser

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


def scope(dependencies: dict[str, list[str]], **fields: object) -> dict[str, object]:
    cases = [
        dict(
            id=case,
            intent="CHECK BEHAVIOR",
            criteria=["AC1"],
            pages=["/shell"],
            prerequisites=["Viewer"],
            dependencies=parts,
        )
        | fields
        for case, parts in dependencies.items()
    ]
    return start(page="/shell") | dict(cases=cases, selected=list(dependencies))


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
) -> None:
    run, case, attempt = key
    token = issue(capsys, run, case, revision, attempt)
    result = await browser.act(steps or [READ], token, screenshot=True)
    assert result.ok
    assert (
        record(
            dict(
                kind="assessment",
                case=case,
                attempt=attempt,
                batch=token,
                actual="Visible",
                conclusion="match",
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
