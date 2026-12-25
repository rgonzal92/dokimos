"""Measure with DOKIMOS_DRAFT_BENCHMARK=1 pytest -qs tests/test_draft.py."""

import math
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import msgspec
import pytest
from playwright.async_api import Page, Route

from browser_harness import Harness, ref
from dokimos.browser.shared import Client, Request
from dokimos.browser.shared.protocol import Reply
from dokimos.core.config import load_config
from dokimos.core.models import Act, MacroStep, Outcome, Reset, Snapshot
from dokimos.surface import build_info
from dokimos.surface.cli import main
from report_helpers import decision, record, start
from synthetic_app import serve, snapshot_id_of, system_browser
from test_shared_browser import _NO_START, SETTINGS, attached_owner
from test_shared_browser import _close_shared_browser as _close_shared_browser
from test_shared_browser import project as project

pytestmark = pytest.mark.asyncio(loop_scope="module")
Execute = Callable[[Act | Snapshot | Reset], Awaitable[Outcome | Reply]]


async def test_local(capsys: pytest.CaptureFixture[str]) -> None:
    async with serve() as url:
        SETTINGS.write_text(f'[app]\nbase_url="{url}"\n[browser]\nexecutable_path="{system_browser()}"')
        app = Harness(Path(".dokimos/state.db"), load_config())
        launches: list[str | Path] = []
        app.on_launch = launches.append
        try:
            await app.reset(reload_auth=False)
            await app.act([MacroStep("goto", "/items/1")])
            await measure(app.page, app.browser.execute, capsys)
            assert len(launches) == 1
            await blocked_reads(app.page, app.browser.execute, capsys, Reset(False))
        finally:
            await app.close()


async def test_shared(capsys: pytest.CaptureFixture[str]) -> None:
    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            await client.call(Request.tool(Act([MacroStep("goto", "/items/1")])))
            await measure(session.page, lambda cmd: client.call(Request.tool(cmd)), capsys)
            await blocked_reads(session.page, lambda cmd: client.call(Request.tool(cmd)), capsys, Reset())
        finally:
            client.close()


async def measure(page: Page, execute: Execute, capsys: pytest.CaptureFixture[str]) -> None:
    async def wrong_value(route: Route) -> None:
        await route.fulfill(json={"draft": False, "note": "response-canary"})

    await page.route("**/orders/1", wrong_value)
    await page.set_content("""<!doctype html><button onclick="fetch('/orders/1',
        {method:'PATCH',body:'request-canary'})">Save draft</button><button></button>""")
    requests: list[str] = []
    page.context.on("request", lambda req: requests.append(req.method))
    times: dict[tuple[bool, str], list[float]] = {}
    sizes: dict[tuple[bool, str], set[int]] = {}
    samples = 20 if os.environ.get("DOKIMOS_DRAFT_BENCHMARK") == "1" else 2
    for i in range(samples):
        enabled = bool(i % 2)
        data = await draft(f"draft{i}", enabled, execute, capsys)
        assert requests == ["PATCH"] * (i + 1)
        for name, duration, size in data:
            times.setdefault((enabled, name), []).append(duration)
            sizes.setdefault((enabled, name), set()).add(size)
    await draft("missing", True, execute, capsys, missing=True)
    assert requests == ["PATCH"] * (samples + 1)
    await page.context.set_offline(True)
    for run in ("draft0", "draft1", "missing"):
        assert main(argv=["report", run]) == 0
        report = capsys.readouterr().out
        assert "canary" not in report
        assert ("observed 200" in report) == (run != "draft0")
    assert not page.is_closed()
    if samples == 2:
        return
    for key, values in times.items():
        ordered = sorted(values)
        with capsys.disabled():
            print(key, sizes[key], *(round(ordered[math.ceil(p * len(values)) - 1], 1) for p in (0.5, 0.95)))


async def draft(
    run: str, enabled: bool, execute: Execute, capsys: pytest.CaptureFixture[str], *, missing: bool = False
) -> list[tuple[str, float, int]]:
    case: dict[str, object] = dict(
        id="C0", intent="CHECK BEHAVIOR", criteria=["AC1"], pages=["/items/:id"], prerequisites=[]
    )
    if enabled:
        case.update(
            api=dict(method="PATCH", path="/orders/:id", status=200),
            accessibility={"required": "button-name", "region": "dialog" if missing else ""},
        )
    assert record(start("run", "/items/:id") | dict(cases=[case], selected=["C0"]), run) == 0
    scope = "dialog" if missing else "document"
    expected = "Save draft visible" + (
        f"\nAPI PATCH /orders/:id 200\nAccessibility button-name in {scope}" if enabled else ""
    )
    assert record(decision("C0") | dict(source="User", expected=expected), run) == 0
    key = dict(case="C0", attempt=1)
    journal = Path(".dokimos/runs", run, "report.jsonl")
    data = []
    token = ""
    for name in ("api", "scan"):
        tree = (await execute(Snapshot())).text
        batch = dict(kind="batch", **key, revision="abc", record="item1")
        if enabled:
            batch.update(snapshot_id=snapshot_id_of(tree), verify_api=name == "api", scan=name == "scan")
        capsys.readouterr()
        assert record(batch, run) == 0
        token = capsys.readouterr().out.strip()
        target = ref(tree, "button Save draft")
        step = MacroStep("click", target) if name == "api" else MacroStep("check", target, "visible")
        cmd = Act([step], token, screenshot=True)
        begin = time.perf_counter()
        reply = await execute(cmd)
        elapsed = (time.perf_counter() - begin) * 1000
        assert reply.result and reply.result.ok, reply
        event = msgspec.json.decode(journal.read_bytes().splitlines()[-1])[1]
        assert (name in event) == enabled, event
        data.append((name, elapsed, len(msgspec.json.encode(event[name])) if enabled else 0))
    claim = dict(
        kind="assessment", **key, batch=token, actual="Save draft visible", decisive=True, conclusion="match"
    )
    assert record(claim, run) == 0
    saved = journal.read_text()
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    verdict = "BLOCKED" if missing else "FAIL" if enabled else "PASS"
    assert f"## C0 {verdict}" in report, report
    assert ("Gap: unavailable" in report) == missing
    if not enabled:
        assert all(f'"{key}"' not in saved for key in ("verify_api", "api", "scan", "accessibility"))
    assert ("observed 200" in report) == enabled
    assert ("button-name violation" in report) == (enabled and not missing)
    assert "canary" not in report + saved
    assert journal.read_text() == saved
    return data


async def blocked_reads(
    page: Page, execute: Execute, capsys: pytest.CaptureFixture[str], reset: Reset
) -> None:
    await page.context.set_offline(False)
    requests: list[str] = []
    page.context.on("request", lambda req: requests.append(req.method))
    tree = (await execute(Snapshot())).text
    api = dict(method="PATCH", path="/orders/:id", status=200, requires="readback")
    case = dict(id="C0", intent="CHECK BEHAVIOR", criteria=["AC1"], pages=["/items/:id"], prerequisites=[])
    event = start("run", "/items/:id") | dict(selected=["C0"])
    for invalid in (dict(url="/orders/1"), dict(template="../order"), dict(approval={"expires_ms": 1})):
        assert record(event | dict(cases=[case | dict(api=api | invalid)]), "invalid") == 1
    await page.evaluate("localStorage.account='original-canary'")
    for run in ("denied", "changed", "expired", "revision"):
        assert record(event | dict(cases=[case | dict(api=api)]), run) == 0
        rule = decision("C0") | dict(
            source="User", authorized=run != "denied", revision="abc", expected="API PATCH /orders/:id 200"
        )
        assert record(rule, run) == 0
        if run == "changed":
            await page.evaluate("localStorage.account='changed-canary'")
        if run == "expired":
            await page.evaluate("localStorage.clear()")
        batch = dict(
            kind="batch",
            case="C0",
            attempt=1,
            record="item1",
            revision="def" if run == "revision" else "abc",
            verify_api=True,
            snapshot_id=snapshot_id_of(tree),
        )
        assert record(batch, run) == 1
        cmd = Act([MacroStep("click", ref(tree, "button Save draft"))], f"b.000000000000.{run}")
        assert (await execute(cmd)).error
    assert not requests
    await page.context.set_offline(True)
    for run in ("denied", "changed", "expired", "revision"):
        assert main(argv=["report", run]) == 0
        out, err = capsys.readouterr()
        assert "## C0 BLOCKED" in out and "Independent API reads are disabled" in out
        assert "canary" not in out + err + Path(".dokimos/runs", run, "report.jsonl").read_text()
    assert not requests
    assert not (await execute(reset)).error
    assert not requests
