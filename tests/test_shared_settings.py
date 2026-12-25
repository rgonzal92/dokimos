import asyncio
from pathlib import Path
from typing import cast

import msgspec
import pytest
from playwright.async_api import Route

from browser_harness import Harness
from browser_harness import browser as browser
from dokimos.core.models import MacroStep as Step
from dokimos.core.report import Live
from dokimos.surface.cli import main
from report_helpers import record, start
from test_preparation import BATCH, CHANGE, DECISION, LIVE, STANDING, approve, binding, orders

pytestmark = pytest.mark.asyncio(loop_scope="module")
MARKERS = LIVE | dict(ready=["h1", "Products / Staging"], identity=["#name", "Compact rows"])


class Display:
    version = 7
    value = "Off"
    receipt = "initial"

    def __init__(self) -> None:
        self.writes: list[str] = []
        self.requests = 0

    async def submit(self, route: Route) -> None:
        self.requests += 1
        request = route.request.post_data_json
        assert request
        if request["version"] == self.version:
            self.value, self.receipt = request["value"], request["operation"]
            self.version += 1
            self.writes.append(self.value)
        await route.fulfill(json=dict(version=self.version, value=self.value, receipt=self.receipt))

    async def open(self, browser: Harness, run: str) -> None:
        await orders(browser)
        await browser.page.route("**/compact", self.submit)
        await browser.page.set_content("""
            <span id="account">Sandbox</span><span id="agency">North</span><span id="role">Manager</span>
            <h1>Products / Staging</h1>
            <table><tr><td id="name">Compact rows</td><td id="value">Off</td><td id="version">v7</td>
            <td id="receipt">initial</td><td><button></button></td></tr></table>
            <script>
            function show(version, value, operation) {
                const button = document.querySelector('button')
                button.innerText = 'Compact rows ' + value + ' v' + version + ' ' + operation
                button.onclick = async () => {
                    const response = await fetch('/compact', {
                        method:'POST', headers:{'Content-Type':'application/json'},
                        body:JSON.stringify({version,value,operation})
                    })
                    const data = await response.json()
                    document.querySelector('#value').innerText = data.value
                    document.querySelector('#version').innerText = 'v' + data.version
                    document.querySelector('#receipt').innerText = data.receipt
                    show(data.version, 'Off', 'undo')
                }
            }
            show(7, 'On', 'apply')
            </script>
        """)
        scope = start("test", "/items/:id")
        cast(list[dict[str, object]], scope["cases"])[1]["shared"] = ["compact"]
        assert record(scope, run) == 0


def decision(
    restore: str = "", *, setting: str = "Compact rows", protected: bool = True, version: str = ""
) -> dict[str, object]:
    old, new, default_version, receipt, op = (
        ("On", "Off", "v8", "apply", "undo") if restore else ("Off", "On", "v7", "initial", "apply")
    )
    version = version or default_version
    shared = dict(
        protection="staging-display-cas",
        version=["#version", version],
        receipt=["#receipt", receipt],
        operation=op,
    )
    prepare = CHANGE | dict(
        record="compact",
        after=new,
        button=f"{setting} {new} {version} {op}",
        cleanup="none" if restore else "restore",
        restore=restore,
        shared=shared if protected else None,
    )
    live = MARKERS | dict(prepare=prepare, state=["#value", old], identity=["#name", setting])
    return {
        **DECISION,
        "live": live,
        "attempt": 2 if restore else 1,
        "source": "User",
        "note": "Staging display",
        "expected": new,
    }


@pytest.mark.parametrize(("restore", "last"), [("", 99997), ("apply", 99998)])
async def test_shared_version_reserves_room_for_cleanup(restore: str, last: int) -> None:
    def at(version: int) -> Live:
        return msgspec.convert(decision(restore, version=f"v{version}")["live"], type=Live)

    assert ("#version", f"v{last + 1}") in at(last).row(result=True)
    with pytest.raises(msgspec.ValidationError, match="Verify live.prepare.shared"):
        at(last + 1)


async def permit(
    browser: Harness, capsys: pytest.CaptureFixture[str], run: str, restore: str = ""
) -> tuple[str, list[Step]]:
    scope = await binding(browser)
    assert record(decision(restore), run) == 0
    batch = BATCH | scope | dict(record="compact", attempt=2 if restore else 1)
    capsys.readouterr()
    assert record(batch, run) == 1
    approve("save", capsys)
    assert record(batch, run) == 0
    button = "Compact rows Off v8 undo" if restore else "Compact rows On v7 apply"
    return capsys.readouterr().out.strip(), [Step("click", "role:button:" + button, scope=scope["row"])]


@pytest.mark.parametrize("concurrent", [True, False])
async def test_restore_only_our_version(
    browser: Harness, capsys: pytest.CaptureFixture[str], concurrent: bool
) -> None:
    run = f"restore-{concurrent}"
    app = Display()
    await app.open(browser, run)
    change, steps = await permit(browser, capsys, run)
    assert (await browser.act(steps, change)).ok
    assert app.writes == ["On"]
    cleanup, steps = await permit(browser, capsys, run, change)
    if concurrent:
        app.version, app.receipt = 10, "other"
    result = await browser.act(steps, cleanup)
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert app.requests == 2
    if concurrent:
        assert not result.ok and app.writes == ["On"] and app.receipt == "other"
        assert "Outstanding cleanup for compact" in report and cleanup in report
    else:
        assert result.ok and app.writes == ["On", "Off"]
        assert "Verified cleanup for compact" in report and "Outstanding cleanup" not in report


async def test_high_risk_or_unprotected_controls_never_get_a_batch(browser: Harness) -> None:
    run = "unsafe"
    app = Display()
    await app.open(browser, run)
    for name in ("Permissions", "MFA", "Production mode", "Admin access", "Security checks"):
        assert record(decision(setting=name), run) == 1
    assert record(decision(protected=False), run) == 1
    assert record(DECISION | dict(live=LIVE | dict(identity=["#name", "Roles"], prepare=CHANGE)), run) == 1
    setting = LIVE | dict(ready=["h1", "Product settings"], prepare=CHANGE)
    assert record(DECISION | dict(live=setting), run) == 0
    assert record(BATCH, run) == 0
    assert app.requests == 0


async def test_ordinary_click_cannot_trigger_versioned_setting(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "ordinary"
    app = Display()
    await app.open(browser, run)
    live = MARKERS | dict(state=["#value", "Off"])
    assert record(DECISION | dict(rule="Current", live=live), run) == 0
    scope = await binding(browser)
    capsys.readouterr()
    assert record(BATCH | scope, run) == 0
    token = capsys.readouterr().out.strip()
    result = await browser.act([Step("click", "css:button", scope=scope["row"])], token)
    assert not result.ok and result.steps_completed == app.requests == 0


async def test_production_target_cannot_request_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://prod.example.test/"\n' + STANDING)
    assert record(start()) == 0
    assert record(decision()) == 0
    assert record(BATCH | dict(record="compact")) == 1
    assert "staging" in capsys.readouterr().err


@pytest.mark.parametrize("reason", ["version", "control", "label", "race"])
async def test_missing_proof_stops_and_never_replays(
    browser: Harness, capsys: pytest.CaptureFixture[str], reason: str
) -> None:
    run = f"absent-{reason}"
    app = Display()
    await app.open(browser, run)
    change, steps = await permit(browser, capsys, run)
    if reason == "version":
        await browser.page.evaluate("document.querySelector('#version').innerText = 'v9'")
    elif reason == "control":
        await browser.page.evaluate("document.querySelector('button').innerText = 'Save'")
    elif reason == "label":
        await browser.page.evaluate("""const b = document.querySelector('button')
            b.setAttribute('aria-label', b.innerText); b.innerText = 'Save'""")
    else:
        app.version, app.receipt, app.value = 8, "other", "On"
    result = await browser.act(steps, change)
    assert not result.ok and result.steps_completed == int(reason == "race")
    assert not app.writes and app.requests == int(reason == "race")
    assert record(BATCH | await binding(browser) | dict(record="compact"), run) == 1
    assert "Never replay" in capsys.readouterr().err


async def test_recheck_dependent_conditions_and_withdraw_stale_credit(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "dependent"
    app = Display()
    await app.open(browser, run)
    decision = DECISION | dict(case="C1", rule="Current", expected="On")
    batch = dict(kind="batch", case="C1", attempt=1, revision="abc", record="other")
    assert record(decision, run) == 0
    assert record(batch, run) == 1
    change, steps = await permit(browser, capsys, run)
    assert (await browser.act(steps, change)).ok
    current = [["#name", "Compact rows"], ["#value", "On"], ["#version", "v8"], ["#receipt", "apply"]]
    for attempt, settings in ((2, current[:2]), (3, current)):
        live = LIVE | dict(ready=MARKERS["ready"], identity=None, state=None, settings=settings)
        assert record(decision | dict(attempt=attempt, live=live), run) == 0
        capsys.readouterr()
        batch.update(attempt=attempt, snapshot_id=(await binding(browser))["snapshot_id"])
        assert record(batch, run) == int(attempt != 3)
    token = capsys.readouterr().out.strip()
    assert (await browser.act([Step("check", "css:#value", "text=On")], token, screenshot=True)).ok
    assessment = dict(
        kind="assessment", case="C1", attempt=3, batch=token, conclusion="match", actual="On", decisive=True
    )
    assert record(assessment, run) == 0
    assert main(argv=["report", run]) == 0 and "## C1 PASS" in capsys.readouterr().out
    cleanup, steps = await permit(browser, capsys, run, change)
    assert (await browser.act(steps, cleanup)).ok
    assert main(argv=["report", run]) == 0 and "## C1 BLOCKED" in capsys.readouterr().out
    assert record(decision | dict(attempt=4, live=live), run) == 0
    assert record(batch | dict(attempt=4), run) == 1


@pytest.mark.parametrize("restoring", [True, False])
async def test_interrupt_after_dispatch_stops_only_dependent_work(
    browser: Harness, capsys: pytest.CaptureFixture[str], restoring: bool
) -> None:
    run = f"lost-{restoring}"
    app = Display()
    await app.open(browser, run)
    token, steps = await permit(browser, capsys, run)
    if restoring:
        assert (await browser.act(steps, token)).ok
        token, steps = await permit(browser, capsys, run, token)
    async with browser.page.expect_response("**/compact", timeout=2500):
        task = asyncio.create_task(browser.act(steps, token))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await browser.reset(reload_auth=False)
    assert record(BATCH | dict(record="compact", attempt=2 if restoring else 1), run) == 1
    batch = dict(kind="batch", case="C1", attempt=1, revision="abc", record="other")
    assert record(DECISION | dict(rule="Current", case="C1"), run) == 0
    assert record(batch, run) == 1
    assert record(DECISION | dict(rule="Current", case="C2"), run) == 0
    assert record(batch | dict(case="C2"), run) == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert f"Outstanding cleanup for compact · {token}" in report and "Never replay" in report
    assert app.writes == (["On", "Off"] if restoring else ["On"])
