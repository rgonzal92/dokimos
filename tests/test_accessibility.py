"""Exercise an opt-in scan through a recorded UI Check on both browser hosts."""

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from playwright.async_api import Page

from browser_harness import Harness, ref
from dokimos.browser.shared import Client, Request
from dokimos.browser.shared.protocol import Reply
from dokimos.core.config import load_config
from dokimos.core.models import Act, MacroStep, Outcome, Snapshot
from dokimos.surface import build_info
from dokimos.surface.cli import main
from report_helpers import decision, record, start
from synthetic_app import serve, snapshot_id_of, system_browser
from test_shared_browser import _NO_START, SETTINGS, attached_owner
from test_shared_browser import _close_shared_browser as _close_shared_browser
from test_shared_browser import project as project

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def check_scan(
    page: Page,
    execute: Callable[[Act | Snapshot], Awaitable[Outcome | Reply]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    await page.set_content("""
    <!doctype html><button id="ready">Open</button><button></button>
    <input value="private-canary"><input aria-label="Filled">
    <img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">
    <p style="color:#eee;background:white">Light text</p>
    """)
    await page.locator("#ready").focus()
    tree = (await execute(Snapshot())).text
    target = ref(tree, "button Open")
    case = dict(
        id="C0",
        intent="CHECK BEHAVIOR",
        criteria=["AC1"],
        pages=["/items/:id"],
        prerequisites=["Viewer"],
        accessibility={},
    )
    assert record(start(page="/items/:id") | dict(cases=[case], selected=["C0"])) == 0
    assert record(decision("C0")) == 0
    capsys.readouterr()
    batch = dict(
        kind="batch",
        case="C0",
        attempt=1,
        revision="abc",
        record="item1",
        snapshot_id=snapshot_id_of(tree),
        scan=True,
    )
    assert record(batch) == 0
    token = capsys.readouterr().out.strip()
    steps = [MacroStep("check", target, "visible")]
    result = await execute(Act(steps, token, screenshot=True))
    assert result.result and result.result.ok, result
    assert await page.evaluate("document.activeElement.id") == "ready"
    assert (
        record(
            dict(
                kind="assessment",
                case="C0",
                attempt=1,
                batch=token,
                actual="Open visible",
                conclusion="match",
                decisive=True,
            )
        )
        == 0
    )
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "## C0 PASS" in report and "Accessibility" in report, report
    for rule in ("button-name", "label", "image-alt", "color-contrast"):
        assert f"{rule} violation" in report, report
    assert "label passed" in report
    assert "private-canary" not in report + Path(".dokimos/runs/trial/report.jsonl").read_text()
    again = await execute(Act(steps))
    assert again.result and again.result.ok


async def test_local(capsys: pytest.CaptureFixture[str]) -> None:
    async with serve() as url:
        SETTINGS.write_text(f'[app]\nbase_url="{url}"\n[browser]\nexecutable_path="{system_browser()}"')
        app = Harness(Path(".dokimos/state.db"), load_config())
        try:
            await app.reset(reload_auth=False)
            await app.snapshot()
            await app.act([MacroStep("goto", "/items/1")])
            await check_scan(app.page, app.browser.execute, capsys)
        finally:
            await app.close()


async def test_shared(capsys: pytest.CaptureFixture[str]) -> None:
    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            await client.call(Request.tool(Act([MacroStep("goto", "/items/1")])))
            await check_scan(session.page, lambda cmd: client.call(Request.tool(cmd)), capsys)
        finally:
            client.close()
