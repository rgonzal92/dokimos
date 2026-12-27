"""Run the bundled scanner at an explicit browser checkpoint (ADR 0021)."""

import asyncio
from typing import get_args

import msgspec
from playwright.async_api import CDPSession, Error, Page

from dokimos.browser import _observer
from dokimos.browser._env import PageEnv
from dokimos.core.accessibility import AccessibilityCheck, Rule, ScanResult, scanner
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
 return root;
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
    frame, context = await _observer.world(cdp)
    for selector in check.frames:
        expression = """(() => {
         const matches = document.querySelectorAll(SELECTOR), el = matches[0];
         if(matches.length===1 && el.tagName==='IFRAME' && !el.hasAttribute('sandbox')
           && el.contentDocument && el.checkVisibility({visibilityProperty:true,opacityProperty:true}))
           return el;
        })()""".replace("SELECTOR", msgspec.json.encode(selector).decode())
        owner = await _observer.evaluate(cdp, context, expression)
        node = await cdp.send("DOM.describeNode", {"objectId": owner["objectId"]})
        frame, context = await _observer.world(cdp, node["node"]["frameId"])
    return frame, context


async def _inventory(cdp: CDPSession, page: Page) -> dict[str, str]:
    """Map live frames to parents, including opaque frames absent from the main tree (ADR 0021)."""
    frames = page.frames
    if len(frames) > 64:
        raise ValueError
    pending = [(await cdp.send("Page.getFrameTree"))["frameTree"]]
    parents: dict[str, str] = {}
    while pending:
        tree = pending.pop()
        node = tree["frame"]
        parents[node["id"]] = node.get("parentId", "")
        children = tree.get("childFrames", [])
        if len(children) + len(pending) + len(parents) > len(frames):
            raise ValueError
        pending.extend(children)
    for child in frames:
        if len(parents) == len(frames):
            break
        if child.parent_frame:
            try:
                session = await page.context.new_cdp_session(child)
            except Error:
                continue
            try:
                info = (await session.send("Target.getTargetInfo"))["targetInfo"]
                parents[info["targetId"]] = info["parentFrameId"]
            finally:
                await session.detach()
    if len(parents) != len(frames):
        raise ValueError
    return parents


_IN_SCOPE = """
function(root) {
 let node = this;
 for(let depth = 0; depth < 64; depth++) {
   if(root.contains(node)) return true;
   const tree = node.getRootNode();
   if(tree === document) return false;
   node = tree.host;
 }
 return null;
}
"""


async def _omitted(cdp: CDPSession, page: Page, frame: str, context: int, root: str) -> bool:
    parents = await _inventory(cdp, page)
    if frame not in parents:
        raise ValueError
    for child, parent in parents.items():
        if parent != frame:
            continue
        owner = await cdp.send("DOM.getFrameOwner", {"frameId": child})
        params = dict(backendNodeId=owner["backendNodeId"], executionContextId=context)
        node = (await cdp.send("DOM.resolveNode", params))["object"]
        call = dict(objectId=node["objectId"], functionDeclaration=_IN_SCOPE, arguments=[dict(objectId=root)])
        inside = (await cdp.send("Runtime.callFunctionOn", call))["result"]["value"]
        if inside is None:
            raise ValueError
        if inside:
            return True
    return False


def admit(env: PageEnv, request: AttemptRequest) -> None:
    _observer.admit(env, request, "Run the accessibility scan", "Run the accessibility scan at a Ref")


async def observe(
    env: PageEnv, request: AttemptRequest, check: AccessibilityCheck, action: _observer.Action
) -> AttemptOutcome:
    observer = _observer.Observer(env, request)

    async def prepare(cdp: CDPSession) -> _observer.Read[ScanResult]:
        frame, context = await _world(cdp, check)
        selector = 'dialog[open], [role="dialog"]' if check.region == "dialog" else check.region
        script = _PREPARE.replace("REGION", msgspec.json.encode(selector).decode())
        root = await _observer.evaluate(cdp, context, script, timeout=1000)

        async def read(outcome: AttemptOutcome | None) -> ScanResult:
            if not outcome or observer.stale(outcome):
                return ScanResult("changed state")
            env.health.require()
            script = await asyncio.to_thread(scanner) + "\n" + _SCAN
            options = dict[str, object](awaitPromise=True, returnByValue=True, timeout=1800)
            result = await _observer.evaluate(cdp, context, script, **options)
            if check.frames and frame != (await _world(cdp, check))[0]:
                return ScanResult("changed state")
            scan = msgspec.convert(result["value"], type=ScanResult)
            if not scan.gap and env.page.main_frame.child_frames:
                if not (check.region or check.frames) or await _omitted(
                    cdp, env.page, frame, context, root["objectId"]
                ):
                    scan = msgspec.structs.replace(scan, gap="frames omitted")
            await observer.confirm()
            return scan

        return read

    outcome, scan = await observer.run(action, prepare, ScanResult, 3)
    if observer.stale(outcome):
        scan = ScanResult("changed state")
    return msgspec.structs.replace(outcome, scan=msgspec.structs.replace(scan, scope=check.scope()))
