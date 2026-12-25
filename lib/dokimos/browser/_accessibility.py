"""Run the bundled scanner at an explicit browser checkpoint (ADR 0021)."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import get_args

import msgspec
from playwright.async_api import CDPSession, Error

from dokimos.browser._health import PageHealth
from dokimos.browser.snapshot import Snapshot
from dokimos.core.accessibility import AccessibilityCheck, Rule, ScanResult, scanner
from dokimos.core.endpoints import page_route
from dokimos.core.report import AttemptOutcome, AttemptRequest

_PREPARE = """
(() => {
 const selector = REGION;
 const find = () => {
   const roots = selector ? [...document.querySelectorAll(selector)].filter(
     el=>el.checkVisibility({visibilityProperty:true,opacityProperty:true})) : [document];
   if(roots.length === 1 && document.readyState === 'complete') return roots[0];
 };
 const markup = () => document.documentElement.outerHTML.replaceAll(' style=""', '');
 const root = find(), before = markup();
 const expire = setTimeout(()=>delete globalThis.takeScope, 30000);
 globalThis.takeScope = () => {
   delete globalThis.takeScope;
   clearTimeout(expire);
   return {root, current:()=>root === find() && markup() === before};
 };
})()
"""

_SCAN = """
axe.frameMessenger({open(){}, post(){return false}});
(async () => {
 const {root, current} = takeScope();
 if(!root) return {gap:'unavailable'};
 if(!current()) return {gap:'changed state'};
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
 if(!current()) return {gap:'changed state'};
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


async def _prepare(cdp: CDPSession, check: AccessibilityCheck) -> tuple[str, int]:
    frame, context = await _world(cdp, check)
    selector = 'dialog[open], [role="dialog"]' if check.region == "dialog" else check.region
    script = _PREPARE.replace("REGION", msgspec.json.encode(selector).decode())
    await cdp.send("Runtime.evaluate", dict(contextId=context, expression=script, timeout=1000))
    return frame, context


async def _scan(
    cdp: CDPSession,
    scope: tuple[str, int],
    view: Snapshot,
    health: PageHealth,
    request: AttemptRequest,
) -> ScanResult:
    check = request.accessibility
    if not check or not request.batch:
        return ScanResult("unavailable")
    frame, context = scope
    health.require()
    source = await asyncio.to_thread(scanner)
    result = await cdp.send(
        "Runtime.evaluate",
        dict(
            contextId=context,
            expression=source + "\n" + _SCAN,
            awaitPromise=True,
            returnByValue=True,
            timeout=1800,
        ),
    )
    if check.frames and frame != (await _world(cdp, check))[0]:
        return ScanResult("changed state")
    await view.check_documents()
    await view.validate(request.cmd.steps)
    await view.live_root(request.batch.snapshot_id, "")
    health.require()
    scan = msgspec.convert(result["result"]["value"], type=ScanResult)
    if not check.region and not check.frames and view.page.main_frame.child_frames and not scan.gap:
        return msgspec.structs.replace(scan, gap="frames omitted")
    return scan


async def observe(
    view: Snapshot,
    health: PageHealth,
    request: AttemptRequest,
    action: Callable[[AttemptRequest], Awaitable[AttemptOutcome]],
) -> AttemptOutcome:
    page, batch, check = view.page, request.batch, request.accessibility
    if not check or not batch:
        return await action(request)
    cdp = scope = None
    url = page.url
    scan = ScanResult("unavailable")
    try:
        if view.main_ref(request.cmd.steps[0].target or ""):
            with suppress(Error, KeyError, ValueError, TimeoutError):
                async with asyncio.timeout(2):
                    await view.live_root(batch.snapshot_id, "")
                    cdp = await page.context.new_cdp_session(page)
                    scope = await _prepare(cdp, check)
        outcome = await action(request)
        result = outcome.result
        if not result.ok or page_route(result.matched_route or "") not in map(page_route, request.pages):
            scan = ScanResult("changed state")
        elif cdp and scope:
            try:
                async with asyncio.timeout(3):
                    scan = await _scan(cdp, scope, view, health, request)
            except TimeoutError:
                scan = ScanResult("timeout")
            except (Error, OSError, ValueError, KeyError):
                scan = ScanResult("unavailable")
    finally:
        if cdp:
            with suppress(Error, TimeoutError):
                async with asyncio.timeout(2):
                    await cdp.detach()
    if url != page.url:
        scan = ScanResult("changed state")
    return msgspec.structs.replace(outcome, scan=msgspec.structs.replace(scan, scope=check.scope()))
