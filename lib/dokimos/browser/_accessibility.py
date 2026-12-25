"""Run the bundled scanner at an explicit browser checkpoint (ADR 0021)."""

import asyncio
from contextlib import suppress
from typing import get_args

import msgspec
from playwright.async_api import CDPSession, Error

from dokimos.browser._health import PageHealth
from dokimos.browser.snapshot import Snapshot
from dokimos.core.accessibility import Rule, ScanResult, scanner
from dokimos.core.endpoints import page_route
from dokimos.core.report import AttemptOutcome, AttemptRequest

_SCAN = """
axe.frameMessenger({open(){}, post(){return false}});
axe.run(document, {iframes:false, preload:false, elementRef:true,
 runOnly:{type:'rule', values:RULES}}).then(report=>{
 const rows = [], elements = document.querySelectorAll('*');
 let gap = '';
 for(const [key,outcome] of [['violations','violation'],['incomplete','manual review'],
    ['passes','passed'],['inapplicable','inapplicable']]) {
   for(const {id, impact, nodes} of report[key]) {
     const index = nodes.length ? Array.prototype.indexOf.call(elements, nodes[0].element) + 1 : 0;
     if(nodes.length > 999 || index > 99999) gap = 'truncated';
     rows.push({rule:id, outcome, impact:impact || 'none',count:Math.min(nodes.length,999),
       hint:index > 0 && index <= 99999 ? 'element '+index : 'document'});
   }
 }
 return {gap, rules:rows, version:axe.version};
})
""".replace("RULES", msgspec.json.encode(get_args(Rule)).decode())


async def _run(cdp: CDPSession, script: str) -> ScanResult:
    tree = (await cdp.send("Page.getFrameTree"))["frameTree"]
    world = await cdp.send("Page.createIsolatedWorld", {"frameId": tree["frame"]["id"]})
    result = await cdp.send(
        "Runtime.evaluate",
        {
            "contextId": world["executionContextId"],
            "expression": script + "\n" + _SCAN,
            "awaitPromise": True,
            "returnByValue": True,
            "timeout": 1800,
        },
    )
    return msgspec.convert(result["result"]["value"], type=ScanResult)


async def _scan(view: Snapshot, health: PageHealth, request: AttemptRequest) -> ScanResult:
    page, batch = view.page, request.batch
    if not batch or not view.main_ref(request.cmd.steps[0].target or ""):
        return ScanResult("unavailable")
    try:
        async with asyncio.timeout(3):
            health.require()
            await view.live_root(batch.snapshot_id, "")
            source = await asyncio.to_thread(scanner)
            url = page.url
            cdp = await page.context.new_cdp_session(page)
            try:
                result = await _run(cdp, source)
            finally:
                with suppress(Error):
                    await cdp.detach()
            await view.check_documents()
            await view.validate(request.cmd.steps)
            await view.live_root(batch.snapshot_id, "")
            health.require()
            if url != page.url:
                return ScanResult("changed state")
            if page.main_frame.child_frames and not result.gap:
                return msgspec.structs.replace(result, gap="frames omitted")
            return result
    except TimeoutError:
        return ScanResult("timeout")
    except (Error, OSError, ValueError, KeyError):
        return ScanResult("unavailable")


async def attach(
    view: Snapshot, health: PageHealth, request: AttemptRequest, outcome: AttemptOutcome
) -> AttemptOutcome:
    if request.accessibility is None:
        return outcome
    result = outcome.result
    scan = ScanResult("changed state")
    if result.ok and page_route(result.matched_route or "") in map(page_route, request.pages):
        scan = await _scan(view, health, request)
    return msgspec.structs.replace(outcome, scan=scan)
