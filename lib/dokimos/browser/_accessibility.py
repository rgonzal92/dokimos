"""Run the bundled scanner at an explicit browser checkpoint (ADR 0021)."""

import asyncio
from typing import get_args

import msgspec
from playwright.async_api import CDPSession, Error, Frame, Page

from dokimos.browser import _observer
from dokimos.browser._env import PageEnv
from dokimos.browser._locators import in_frame
from dokimos.browser._roles import EXPLICIT_ROLE
from dokimos.core.accessibility import AccessibilityCheck, Rule, ScanResult, scanner
from dokimos.core.report import AttemptOutcome, AttemptRequest

_PREPARE = """
(() => {
 const selector = REGION, roleOf = EXPLICIT_ROLE;
 const isDialog = el => {
   const role = roleOf(el);
   return role ? role === 'dialog' : el.matches('dialog[open]');
 };
 const find = elements => {
   if(document.readyState !== 'complete') return;
   if(!selector) return document;
   const candidates = selector === 'dialog' ? elements.filter(isDialog)
     : [...document.querySelectorAll(selector)];
   const roots = candidates.filter(el=>el.checkVisibility({visibilityProperty:true,opacityProperty:true}));
   if(roots.length === 1) return roots[0];
 };
 function* state(elements) {
   const trees = [document];
   for(const tree of trees) {
     const walk = document.createTreeWalker(tree);
     for(let node; (node = walk.nextNode());) {
       yield* [node, node.parentNode, node.nodeValue];
       if(node.nodeType !== Node.ELEMENT_NODE) continue;
       elements.push(node);
       if(node.shadowRoot) trees.push(node.shadowRoot);
       for(const {name,value} of node.attributes) {
         if(name !== 'style' || value) yield* [name,value];
       }
       const style = getComputedStyle(node), box = node.getBoundingClientRect();
       yield* [node.checkVisibility({visibilityProperty:true,opacityProperty:true}),
         box.width, box.height, box.width && box.left + scrollX, box.height && box.top + scrollY,
         style.color, style.backgroundColor, style.opacity, style.clip, style.clipPath,
         style.overflowX, style.overflowY, style.maskImage,
         style.fontSize, style.fontWeight, getComputedStyle(node,'::before').content,
         getComputedStyle(node,'::after').content];
       if(node instanceof HTMLInputElement) yield* [node.checked, node.indeterminate, node.value];
       if(node instanceof HTMLTextAreaElement) yield node.value;
       if(node instanceof HTMLOptionElement) yield node.selected;
     }
   }
 }
 const snapshot = () => {
   const parts = [], elements = [];
   let remaining = 2000000;
   for(const part of state(elements)) {
     remaining -= typeof part === 'string' ? part.length : 0;
     if(remaining < 0 || parts.length >= 300000) return null;
     parts.push(part);
   }
   return {parts, elements, root:find(elements)};
 };
 const before = snapshot(), root = before?.root;
 const verify = () => {
   if(!before) return 'truncated';
   if(!root) return 'unavailable';
   const now = snapshot();
   if(!now) return 'truncated';
   if(root !== now.root || now.parts.length !== before.parts.length
      || now.parts.some((v,i)=>v!==before.parts[i]))
     return 'changed state';
 };
 const expire = setTimeout(()=>delete globalThis.takeScope, 30000);
 globalThis.takeScope = () => {
   delete globalThis.takeScope;
   clearTimeout(expire);
   return {root, verify, elements:before?.elements};
 };
 return root;
})()
""".replace("EXPLICIT_ROLE", EXPLICIT_ROLE)

_SCAN = """
axe.frameMessenger({open(){}, post(){return false}});
(async () => {
 const {root, verify, elements} = takeScope();
 const initial = verify();
 if(initial) return {gap:initial};
 const report = await axe.run(root, {iframes:false, preload:false, elementRef:true,
 runOnly:{type:'rule', values:RULES}});
 const rows = [];
 let gap = (root === document ? window.frames.length : root.matches('iframe,frame'))
    || root.querySelector('iframe,frame') ? 'frames omitted' : '';
 for(const [key,outcome] of [['violations','violation'],['incomplete','manual review'],
    ['passes','passed'],['inapplicable','inapplicable']]) {
   for(const {id, impact, nodes} of report[key]) {
     const positions = nodes.slice(0,32).map(n=>elements.indexOf(n.element)+1);
     const index = positions[0] || 0;
     const targets = positions.filter(i=>i>0 && i<=99999);
     if(outcome === 'violation' && targets.length !== nodes.length) gap = 'truncated';
     if(nodes.length > 999 || index > 99999) gap = 'truncated';
     rows.push({rule:id, outcome, targets, impact:impact || 'none',count:Math.min(nodes.length,999),
       hint:index > 0 && index <= 99999 ? 'element '+index : 'document'});
   }
 }
 const final = verify();
 if(final) return {gap:final};
 return {gap, rules:rows, version:axe.version};
})()
""".replace("RULES", msgspec.json.encode(get_args(Rule)).decode())


async def _world(cdp: CDPSession, check: AccessibilityCheck) -> tuple[list[str], int]:
    frame, context = await _observer.world(cdp)
    path = [frame]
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
        path.append(frame)
    return path, context


async def _scope(page: Page, selectors: tuple[str, ...]) -> Frame:
    if not selectors:
        return page.main_frame
    parent = in_frame(page, " >> ".join(selectors[:-1]))
    owner = await parent.locator(selectors[-1]).element_handle(timeout=500)
    try:
        frame = await owner.content_frame()
        if not frame:
            raise ValueError
        return frame
    finally:
        await _observer.cleanup(owner.dispose())


async def _inventory(cdp: CDPSession, scope: Frame, path: list[str]) -> set[str]:
    """Match only the scanned document's direct children, including opaque frames (ADR 0021)."""
    frames = scope.child_frames
    if len(frames) > 64:
        raise ValueError
    tree = (await cdp.send("Page.getFrameTree"))["frameTree"]
    level = {tree["frame"]["id"]: tree}
    for frame in path:
        children = level[frame].get("childFrames", [])
        if len(children) > 64:
            raise ValueError
        level = {child["frame"]["id"]: child for child in children}
    ids = set(level)
    for child in frames:
        if len(ids) == len(frames):
            break
        try:
            session = await scope.page.context.new_cdp_session(child)
        except Error:
            continue
        try:
            info = (await session.send("Target.getTargetInfo"))["targetInfo"]
            if info["parentFrameId"] != path[-1]:
                raise ValueError
            ids.add(info["targetId"])
        finally:
            await _observer.cleanup(session.detach())
    if len(ids) != len(frames):
        raise ValueError
    return ids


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


async def _omitted(cdp: CDPSession, scope: Frame, path: list[str], context: int, root: str) -> bool:
    for child in await _inventory(cdp, scope, path):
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
        path, context = await _world(cdp, check)
        script = _PREPARE.replace("REGION", msgspec.json.encode(check.region).decode())
        root = await _observer.evaluate(cdp, context, script, timeout=1000)

        async def read(outcome: AttemptOutcome | None) -> ScanResult:
            if not outcome or observer.stale(outcome):
                return ScanResult("changed state")
            env.health.require()
            script = await asyncio.to_thread(scanner) + "\n" + _SCAN
            options = dict[str, object](awaitPromise=True, returnByValue=True, timeout=1800)
            result = await _observer.evaluate(cdp, context, script, **options)
            if check.frames and path != (await _world(cdp, check))[0]:
                return ScanResult("changed state")
            scan = msgspec.convert(result["value"], type=ScanResult)
            if not scan.gap and env.page.main_frame.child_frames:
                if not (check.region or check.frames) or await _omitted(
                    cdp, await _scope(env.page, check.frames), path, context, root["objectId"]
                ):
                    scan = msgspec.structs.replace(scan, gap="frames omitted")
            await observer.confirm()
            return scan

        return read

    outcome, scan = await observer.run(action, prepare, ScanResult, 3)
    if observer.stale(outcome):
        scan = ScanResult("changed state")
    return msgspec.structs.replace(outcome, scan=msgspec.structs.replace(scan, scope=check.scope()))
