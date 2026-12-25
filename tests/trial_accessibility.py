"""Run explicitly with AXE_PACKAGE set to the unpacked axe-core 4.14.1 package."""

import hashlib
import json
import os
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path
from statistics import median
from time import perf_counter

import pytest
from playwright.async_api import CDPSession, Page

from browser_harness import Harness, ref
from dokimos.browser.shared import Client, Request
from dokimos.core.config import load_config
from dokimos.core.models import Act, MacroStep, Snapshot
from dokimos.surface import build_info
from synthetic_app import serve, system_browser
from test_shared_browser import _NO_START, SETTINGS, attached_owner
from test_shared_browser import _close_shared_browser as _close_shared_browser
from test_shared_browser import project as project

SHA = "29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c"


def engine(path: Path) -> str:
    asset = path.read_bytes()
    if hashlib.sha256(asset).hexdigest() != SHA:
        raise ValueError("scanner integrity")
    return asset.decode()


def test_offline_asset(tmp_path: Path) -> None:
    package = Path(os.environ["AXE_PACKAGE"])
    target = tmp_path / "axe.min.js"
    with pytest.raises(FileNotFoundError):
        engine(target)
    for file in ("axe.min.js", "LICENSE", "LICENSE-3RD-PARTY.txt"):
        shutil.copyfile(package / file, tmp_path / file)
    assert "Mozilla Public License, version 2.0" in (tmp_path / "LICENSE").read_text()
    assert (tmp_path / "LICENSE-3RD-PARTY.txt").stat().st_size
    assert engine(target).startswith("/*! axe v4.14.1")
    target.write_bytes(target.read_bytes() + b" ")
    with pytest.raises(ValueError, match="integrity"):
        engine(target)


PAGE = """
<!doctype html>
<meta http-equiv="Content-Security-Policy" content="script-src 'none'">
<button id="ok">Save draft</button><input value="private-canary">
<iframe srcdoc="<iframe srcdoc='<button></button>'></iframe>"></iframe>
<iframe sandbox srcdoc="<button></button>"></iframe>
"""
STATE = """() => [document.documentElement.outerHTML, document.activeElement.id,
 document.querySelector('input').value, window.axe, scrollX, scrollY]"""
SCAN = """
axe.frameMessenger({open(){},post(){return false}});
axe.run(document, {iframes:false, preload:false,
 runOnly:{type:'rule', values:['button-name','label','image-alt','color-contrast']}})
.then(report=>Object.fromEntries(['violations','incomplete','passes','inapplicable'].map(
 k=>[k,report[k].map(r=>[r.id,r.nodes.length])])))
"""


async def listeners(cdp: CDPSession, context: int) -> int:
    result = await cdp.send(
        "Runtime.evaluate",
        {
            "contextId": context,
            "includeCommandLineAPI": True,
            "expression": "Object.values(getEventListeners(window)).flat().length",
        },
    )
    return int(result["result"]["value"])


async def scan(cdp: CDPSession, frame: str, js: str) -> str:
    world = await cdp.send("Page.createIsolatedWorld", {"frameId": frame, "worldName": "trial"})
    context = world["executionContextId"]
    before = await listeners(cdp, context)
    result = await cdp.send(
        "Runtime.evaluate",
        {
            "contextId": context,
            "expression": js + "\n" + SCAN,
            "awaitPromise": True,
            "returnByValue": True,
        },
    )
    assert "exceptionDetails" not in result
    assert await listeners(cdp, context) == before
    return json.dumps(result["result"]["value"], separators=(",", ":"))


async def trial(
    page: Page, check: Callable[[str], Awaitable[None]], snapshot: Callable[[], Awaitable[str]]
) -> None:
    js = engine(Path(os.environ["AXE_PACKAGE"]) / "axe.min.js")
    await page.set_content(PAGE)
    await page.evaluate("""() => setTimeout(()=>{
        let dialog = document.createElement('dialog')
        dialog.innerHTML = '<button></button>'
        document.body.appendChild(dialog)
        dialog.show()
    }, 60)""")
    await page.locator("dialog").wait_for()
    await page.locator("#ok").focus()
    token = ref(await snapshot(), "button Save draft")
    state = await page.evaluate(STATE)
    requests = []
    page.on("request", lambda req: requests.append(req.resource_type))
    cdp = await page.context.new_cdp_session(page)
    try:
        tree = (await cdp.send("Page.getFrameTree"))["frameTree"]
        child = next(frame for frame in tree["childFrames"] if frame.get("childFrames"))
        assert await page.main_frame.child_frames[1].evaluate("origin") == "null"
        nested = child["childFrames"][0]["frame"]["id"]
        assert '"button-name",1' in await scan(cdp, nested, js)
        for enabled in (False, True):
            timings = []
            result = ""
            for _ in range(10):
                start = perf_counter()
                result = await scan(cdp, tree["frame"]["id"], js) if enabled else ""
                await check(token)
                timings.append(round(1000 * (perf_counter() - start), 1))
                if enabled:
                    assert '"button-name",1' in result and '"label",1' in result
                    assert "private-canary" not in result
                assert await page.evaluate(STATE) == state
            print(
                "scan",
                enabled,
                "bytes",
                len(result),
                "requests",
                len(requests),
                "ms p50/p95",
                round(median(timings), 1),
                max(timings),
            )
            assert requests == []
    finally:
        await cdp.detach()


@pytest.mark.asyncio(loop_scope="module")
async def test_local() -> None:
    async with serve() as url:
        SETTINGS.write_text(f'[app]\nbase_url="{url}"\n[browser]\nexecutable_path="{system_browser()}"')
        app = Harness(Path(".dokimos/state.db"), load_config())
        try:
            await app.reset(reload_auth=False)
            await app.snapshot()
            await app.act([MacroStep("goto", "/items/1")])

            async def check(token: str) -> None:
                assert (await app.act([MacroStep("check", token, "visible")])).ok

            await trial(app.page, check, app.snapshot)
        finally:
            await app.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_shared() -> None:
    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            await client.call(Request.tool(Act([MacroStep("goto", "/items/1")])))

            async def check(token: str) -> None:
                outcome = await client.call(Request.tool(Act([MacroStep("check", token, "visible")])))
                assert outcome.result and outcome.result.ok

            async def snapshot() -> str:
                return (await client.call(Request.tool(Snapshot()))).text

            await trial(session.page, check, snapshot)
        finally:
            client.close()
