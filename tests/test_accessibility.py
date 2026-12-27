"""Exercise an opt-in scan through a recorded UI Check on both browser hosts."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from html import escape
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from playwright.async_api import Page

from browser_harness import Harness, ref
from dokimos.browser.shared import Client, Request
from dokimos.browser.shared.protocol import Reply
from dokimos.core.config import load_config
from dokimos.core.models import Act, MacroStep, Outcome, Reset, Snapshot
from dokimos.surface import build_info
from dokimos.surface.cli import main
from report_helpers import decision, record, start
from synthetic_app import serve, snapshot_id_of, system_browser
from test_browser_monitoring import Capture
from test_browser_monitoring import capture_hook as capture_hook
from test_shared_browser import _NO_START, SETTINGS, attached_owner
from test_shared_browser import _close_shared_browser as _close_shared_browser
from test_shared_browser import project as project

pytestmark = pytest.mark.asyncio(loop_scope="module")


_INNER = "<dialog open><button></button><button></button></dialog>"
_NESTED = f'<iframe id="inner" srcdoc="{escape(_INNER)}"></iframe>'
_CART = '<section id="cart"><button>Save</button></section>'
_DIALOG = '<div role="dialog" aria-label="Main"><button>Continue</button></div>'
_OTHER = '<div role="dialog " aria-label="Other"><button></button></div>'
_SHADOW_DIALOG = """
<div id="host"></div>
<script>host.attachShadow({mode:"open"}).innerHTML = '<dialog open><button></button></dialog>'</script>
"""
_MODE = """
<style>#mode:checked ~ #bad {display:none}</style>
<section id="cart">
  <input aria-label="Mode" id="mode" type="checkbox" value="private-canary">
  <button>Continue</button><button id="bad"></button>
</section>
"""
_SHADOW = """
<section id="cart"><button>Continue</button><div id="host"></div></section>
<script>host.attachShadow({mode:"open"}).innerHTML = '<button id="bad"></button>'</script>
"""
_NAME_SHADOW = "host.shadowRoot.querySelector('#bad').ariaLabel = 'Save'"
_OPAQUE = '<iframe sandbox srcdoc="<iframe></iframe>"></iframe>'
_SHADOW_FRAMES = {
    name: f"""
    <div id="host"></div>
    <script>
        host.attachShadow({{mode:"{mode}"}}).innerHTML =
            '<iframe {sandbox} srcdoc="<button></button>"></iframe>'
    </script>
    """
    for name, mode, sandbox in (
        ("open", "open", ""),
        ("closed", "closed", ""),
        ("opaque", "closed", "sandbox"),
    )
}
_SCENES = pytest.mark.parametrize(
    "scene",
    [
        ("", {}, "PASS", "label passed"),
        pytest.param((_MODE, dict(region="#cart"), "FAIL", "button-name violation"), id="stable-mode"),
        pytest.param(
            (
                _SHADOW + f"<script>{_NAME_SHADOW}</script>",
                dict(region="#cart"),
                "PASS",
                "Required button-name passed (2",
            ),
            id="stable-shadow",
        ),
        pytest.param(
            (
                _CART + "<script>document.head.append(' '.repeat(2000001))</script>",
                dict(region="#cart"),
                "BLOCKED",
                "Gap: truncated",
            ),
            id="state-limit",
        ),
        ("<button>Test</button>", dict(region=""), "cancel", ""),
        ("<button>Test</button>", dict(region=""), "reset", ""),
        (
            "<button></button>" + _CART,
            dict(region="#cart"),
            "PASS",
            "button-name passed",
        ),
        (
            f'<iframe id="outer" srcdoc="{escape(_NESTED)}"></iframe>',
            dict(frames=["#outer", "#inner"], region="dialog"),
            "FAIL",
            "button-name violation (2",
        ),
        (
            '<iframe id="outer" sandbox srcdoc="<button></button>"></iframe>',
            dict(frames=["#outer"]),
            "BLOCKED",
            "Gap:",
        ),
        (
            '<section id="cart"><button>Save</button><iframe></iframe></section>',
            dict(region="#cart"),
            "BLOCKED",
            "frames omitted",
        ),
        pytest.param(
            (_CART + _OPAQUE, dict(region="#cart"), "PASS", "Required button-name passed"),
            id="nested-opaque-frame-outside",
        ),
        pytest.param(
            (
                f'<iframe id="outer" srcdoc="{escape(_CART + _OPAQUE)}"></iframe>',
                dict(frames=["#outer"], region="#cart"),
                "PASS",
                "Required button-name passed",
            ),
            id="nested-opaque-frame-outside-in-frame",
        ),
        *(
            pytest.param(
                (html, dict(region="#cart"), verdict, detail),
                id=f"{name}-shadow-frame-{position}",
            )
            for name, frame in _SHADOW_FRAMES.items()
            for position, html, verdict, detail in (
                (
                    "inside",
                    f'<section id="cart"><button>Save</button>{frame}</section>',
                    "BLOCKED",
                    "Gap: frames omitted",
                ),
                ("outside", _CART + frame, "PASS", "Required button-name passed"),
            )
        ),
        (
            """
            <section id="cart"></section>
            <script>
                const outer = cart.attachShadow({mode:"open"});
                outer.innerHTML = '<button>Save</button><span></span>';
                outer.querySelector('span').attachShadow({mode:"open"}).innerHTML = '<iframe></iframe>';
            </script>
            """,
            dict(region="#cart"),
            "BLOCKED",
            "Gap: frames omitted",
        ),
        (
            '<iframe id="cart" srcdoc="<button>Save</button><iframe></iframe>"></iframe>',
            dict(frames=["#cart"]),
            "BLOCKED",
            "frames omitted",
        ),
        ("<dialog></dialog>", dict(region="dialog"), "BLOCKED", "Gap:"),
        *(
            pytest.param((_DIALOG + extra, dict(region="dialog"), "BLOCKED", "Gap: unavailable"), id=name)
            for name, extra in (
                ("dialog-space", _OTHER),
                ("dialog-tab", _OTHER.replace("dialog ", "unknown\tdialog")),
                ("dialog-newline", _OTHER.replace("dialog ", "unknown\ndialog")),
                ("dialog-shadow", _SHADOW_DIALOG),
            )
        ),
        pytest.param(
            (
                '<div role="unknown DIALOG\t"><button>Continue</button></div>'
                '<div role="mark dialog"><button></button></div>'
                '<div role="mark\tdialog"><button></button></div><dialog hidden open></dialog>',
                dict(region="dialog"),
                "PASS",
                "Required button-name passed (1",
            ),
            id="dialog-first-recognized-role",
        ),
        pytest.param(
            (_SHADOW_DIALOG, dict(region="dialog"), "FAIL", "Required button-name violation (1"),
            id="dialog-shadow-only",
        ),
        ('<section id="cart">Empty</section>', dict(region="#cart"), "BLOCKED", "inapplicable"),
        ("<button>Save</button><iframe></iframe>", dict(region=""), "BLOCKED", "frames omitted"),
        (
            '<dialog><button></button></dialog><script>setTimeout(()=>document.querySelector("dialog").show(),40)</script>',
            dict(region="dialog"),
            "FAIL",
            "button-name violation",
        ),
    ],
)
Scene = tuple[str, dict[str, Any], str, str]


async def check_scan(
    page: Page,
    execute: Callable[[Act | Snapshot | Reset], Awaitable[Outcome | Reply]],
    capsys: pytest.CaptureFixture[str],
    scene: Scene,
    reset: Reset,
) -> None:
    html, scope, status, detail = scene
    await page.set_content(
        '<!doctype html><button id="ready">Open</button>'
        + (
            html
            or """
    <button></button>
    <input value="private-canary"><input aria-label="Filled">
    <img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">
    <p style="color:#eee;background:white">Light text</p>
    """
        )
    )
    if "setTimeout" in html:
        await page.locator("dialog").wait_for()
    await page.locator("#ready").focus()
    tree = (await execute(Snapshot())).text
    target = ref(tree, "button Open")
    case: dict[str, object] = dict(
        id="C0",
        intent="CHECK BEHAVIOR",
        criteria=["AC1"],
        pages=["/items/:id"],
        prerequisites=["Viewer"],
        accessibility=dict(required="button-name", **scope) if scope else {},
    )
    if status == "FAIL" and scope.get("frames"):
        case["api"] = dict(method="PATCH", path="/orders/:id", status=200)
    assert record(start(page="/items/:id") | dict(cases=[case], selected=["C0"])) == 0
    d = decision("C0")
    if scope:
        location = " > ".join([*map(str, scope.get("frames", [])), str(scope.get("region") or "document")])
        d.update(source="User", expected=f"Accessibility button-name in {location}")
    assert record(d) == 0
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
    cmd = Act(steps, token, screenshot=True)
    if status == "cancel":
        pending = asyncio.ensure_future(execute(cmd))
        async with asyncio.timeout(5):
            while '"kind":"began"' not in Path(".dokimos/runs/trial/report.jsonl").read_text():
                await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not (await execute(reset)).error
        assert main(argv=["report", "trial"]) == 0
        assert "## C0 BLOCKED" in capsys.readouterr().out
        return
    if status == "reset":
        assert not (await execute(reset)).error
        stale = await execute(cmd)
        assert stale.error or stale.result and not stale.result.ok
        assert main(argv=["report", "trial"]) == 0
        assert "## C0 BLOCKED" in capsys.readouterr().out
        return
    result = await execute(cmd)
    assert result.result and result.result.ok, result
    if status == "FAIL":
        if scope.get("region") == "dialog" and not scope.get("frames"):
            await page.locator("dialog").evaluate("el=>el.remove()")
        assert record(batch) == 0
        token = capsys.readouterr().out.strip()
        repeated = await execute(Act(steps, token, screenshot=True))
        assert repeated.result and repeated.result.ok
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
    assert f"## C0 {status}" in report and detail in report, report
    assert "private-canary" not in str(result) + report + Path(".dokimos/runs/trial/report.jsonl").read_text()
    if status == "FAIL":
        assert report.count(detail) == 1
    if scope:
        return
    for rule in ("button-name", "label", "image-alt", "color-contrast"):
        assert f"{rule} violation" in report, report
    assert "label passed" in report
    import json

    assert main(argv=["audit", "--detail", "--run", "trial"]) == 0
    checks = json.loads(capsys.readouterr().out)["latest_run"]["checks"]
    assert checks["ui/ok"] == 1 and checks["accessibility/violation"] == 4
    again = await execute(Act(steps))
    assert again.result and again.result.ok


@pytest_asyncio.fixture(loop_scope="module")
async def app() -> AsyncIterator[Harness]:
    async with serve() as url:
        SETTINGS.write_text(f'[app]\nbase_url="{url}"\n[browser]\nexecutable_path="{system_browser()}"')
        app = Harness(Path(".dokimos/state.db"), load_config())
        try:
            await app.reset(reload_auth=False)
            await app.snapshot()
            await app.act([MacroStep("goto", "/items/1")])
            yield app
        finally:
            await app.close()


@_SCENES
async def test_local(app: Harness, capsys: pytest.CaptureFixture[str], scene: Scene) -> None:
    await check_scan(app.page, app.browser.execute, capsys, scene, Reset(False))


@pytest.mark.parametrize(
    ("html", "change"),
    [
        pytest.param(_MODE, "mode.checked = true", id="live-property"),
        pytest.param(_MODE, "document.styleSheets[0].insertRule('#bad{display:none}')", id="stylesheet"),
        pytest.param(
            _MODE.replace('id="bad">', 'id="bad">Confirm'),
            "document.styleSheets[0].insertRule('#bad{clip-path:inset(100%)}')",
            id="clipped",
        ),
        pytest.param(_SHADOW, _NAME_SHADOW, id="shadow"),
    ],
)
async def test_scan_after_screen_change(
    app: Harness, capture_hook: Capture, capsys: pytest.CaptureFixture[str], html: str, change: str
) -> None:
    capture, screenshot = capture_hook
    button = app.page.locator("#bad")

    async def change_after_capture() -> bytes:
        image = await screenshot()
        assert await button.is_visible() and not await button.get_attribute("aria-label")
        await app.page.evaluate(change)
        assert (
            not await button.is_visible()
            or await button.get_attribute("aria-label") == "Save"
            or await button.evaluate("el => getComputedStyle(el).clipPath === 'inset(100%)'")
        )
        return image

    capture.side_effect = change_after_capture
    scene = (html, dict(region="#cart"), "BLOCKED", "Gap: changed state")
    await check_scan(app.page, app.browser.execute, capsys, scene, Reset(False))
    assert capture.await_count == 1


@_SCENES
async def test_shared(capsys: pytest.CaptureFixture[str], scene: Scene) -> None:
    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            await client.call(Request.tool(Act([MacroStep("goto", "/items/1")])))
            await check_scan(session.page, lambda cmd: client.call(Request.tool(cmd)), capsys, scene, Reset())
        finally:
            client.close()


@pytest.mark.parametrize(
    "source, expected",
    [
        ("AC1", "Accessibility button-name in document"),
        ("User", "Accessibility button-name in #orders"),
    ],
)
async def test_require_exact_user_confirmation(
    source: str, expected: str, capsys: pytest.CaptureFixture[str]
) -> None:
    case: dict[str, object] = dict(
        id="C0", intent="CHECK BEHAVIOR", criteria=["AC1"], pages=["/items"], prerequisites=["Viewer"]
    )
    check = dict(required="button-name")
    for invalid in (dict(region="div button"), dict(frames=["#token"]), dict(required="unknown")):
        assert (
            record(start() | dict(cases=[case | dict(accessibility=check | invalid)], selected=["C0"])) == 1
        )
    assert record(start() | dict(cases=[case | dict(accessibility=check)], selected=["C0"])) == 0
    assert record(decision("C0") | dict(source=source, expected=expected)) == 0
    capsys.readouterr()
    assert (
        record(
            dict(
                kind="batch",
                case="C0",
                attempt=1,
                revision="abc",
                record="item1",
                snapshot_id="s1",
                scan=True,
            )
        )
        == 1
    )
    assert "Confirm the exact required accessibility rule" in capsys.readouterr().err
