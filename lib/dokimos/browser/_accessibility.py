"""Run the bundled scanner at an explicit browser checkpoint (ADR 0021)."""

import asyncio
from contextlib import suppress
from typing import get_args

import msgspec
from playwright.async_api import CDPSession, Error

from dokimos.browser._health import PageHealth
from dokimos.browser.snapshot import Snapshot
from dokimos.core.accessibility import AccessibilityCheck, Rule, ScanResult, scanner
from dokimos.core.endpoints import page_route
from dokimos.core.report import AttemptOutcome, AttemptRequest

_SCAN = """
axe.frameMessenger({open(){}, post(){return false}});
(async () => {
 const selector = REGION;
 const roots = selector ? [...document.querySelectorAll(selector)].filter(
   el=>el.checkVisibility({visibilityProperty:true,opacityProperty:true})) : [document];
 if(roots.length !== 1 || document.readyState !== 'complete') return {gap:'unavailable'};
 const root = roots[0], before = document.documentElement.outerHTML;
 const report = await axe.run(root, {iframes:false, preload:false, elementRef:true,
 runOnly:{type:'rule', values:RULES}});
 const rows = [], elements = document.querySelectorAll('*');
 let gap = (root === document ? window.frames.length : root.matches('iframe,frame'))
    || root.querySelector('iframe,frame') ? 'frames omitted' : '';
 for(const [key,outcome] of [['violations','violation'],['incomplete','manual review'],
    ['passes','passed'],['inapplicable','inapplicable']]) {
   for(const {id, impact, nodes} of report[key]) {
     const positions = nodes.slice(0,32).map(n=>Array.prototype.indexOf.call(elements,n.element)+1);
     const index = positions[0] || 0;
     const targets = positions.filter(i=>i>0 && i<=99999);
     if(outcome === 'violation' && targets.length !== nodes.length) gap = 'truncated';
     if(nodes.length > 999 || index > 99999) gap = 'truncated';
     rows.push({rule:id, outcome, targets, impact:impact || 'none',count:Math.min(nodes.length,999),
       hint:index > 0 && index <= 99999 ? 'element '+index : 'document'});
   }
 }
 if(!root.isConnected || document.documentElement.outerHTML !== before) return {gap:'changed state'};
 return {gap, rules:rows, version:axe.version};
})()
""".replace("RULES", msgspec.json.encode(get_args(Rule)).decode())


async def _world(cdp: CDPSession, check: AccessibilityCheck) -> tuple[str, int]:
    tree = (await cdp.send("Page.getFrameTree"))["frameTree"]
    frame = tree["frame"]["id"]
    world = await cdp.send("Page.createIsolatedWorld", {"frameId": frame})
    for selector in check.frames:
        expression = """(() => {
         const matches = document.querySelectorAll(SELECTOR), el = matches[0];
         if(matches.length===1 && el.tagName==='IFRAME' && !el.hasAttribute('sandbox')
           && el.contentDocument && el.checkVisibility({visibilityProperty:true,opacityProperty:true}))
           return el;
        })()""".replace("SELECTOR", msgspec.json.encode(selector).decode())
        owner = await cdp.send(
            "Runtime.evaluate",
            {
                "contextId": world["executionContextId"],
                "expression": expression,
            },
        )
        node = await cdp.send("DOM.describeNode", {"objectId": owner["result"]["objectId"]})
        frame = node["node"]["frameId"]
        world = await cdp.send("Page.createIsolatedWorld", {"frameId": frame})
    return frame, world["executionContextId"]


async def _run(cdp: CDPSession, script: str, check: AccessibilityCheck) -> ScanResult:
    frame, context = await _world(cdp, check)
    selector = 'dialog[open], [role="dialog"]' if check.region == "dialog" else check.region
    result = await cdp.send(
        "Runtime.evaluate",
        {
            "contextId": context,
            "expression": script + "\n" + _SCAN.replace("REGION", msgspec.json.encode(selector).decode()),
            "awaitPromise": True,
            "returnByValue": True,
            "timeout": 1800,
        },
    )
    if check.frames and frame != (await _world(cdp, check))[0]:
        return ScanResult("changed state")
    return msgspec.convert(result["result"]["value"], type=ScanResult)


async def _scan(view: Snapshot, health: PageHealth, request: AttemptRequest) -> ScanResult:
    page, batch = view.page, request.batch
    if not batch or not request.accessibility or not view.main_ref(request.cmd.steps[0].target or ""):
        return ScanResult("unavailable")
    try:
        async with asyncio.timeout(3):
            health.require()
            await view.live_root(batch.snapshot_id, "")
            source = await asyncio.to_thread(scanner)
            url = page.url
            cdp = await page.context.new_cdp_session(page)
            try:
                result = await _run(cdp, source, request.accessibility)
            finally:
                with suppress(Error):
                    await cdp.detach()
            await view.check_documents()
            await view.validate(request.cmd.steps)
            await view.live_root(batch.snapshot_id, "")
            health.require()
            if url != page.url:
                return ScanResult("changed state")
            if (
                not request.accessibility.region
                and not request.accessibility.frames
                and page.main_frame.child_frames
                and not result.gap
            ):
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
    return msgspec.structs.replace(
        outcome, scan=msgspec.structs.replace(scan, scope=request.accessibility.scope())
    )
