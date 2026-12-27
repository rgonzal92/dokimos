"""Keep a browser checkpoint tied to the verified live control."""

import asyncio
from contextlib import suppress

import msgspec
from playwright.async_api import ElementHandle, Error, Locator, Page

from dokimos.browser._env import PageEnv
from dokimos.browser._errors import Cropped
from dokimos.browser._handles import ELEMENT_PATH, FIELDS, control_snapshot, disposed
from dokimos.browser._observer import cleanup
from dokimos.browser._snapshot import Snapshot
from dokimos.core.models import Act, MacroStep
from dokimos.core.report import Batch

_VISIBLE = """async (el, text) => {
    const clearOfPanels = box => {
        const roots = [el];
        let remaining = 1000;
        for (const root of roots) {
            if (root.shadowRoot) roots.push(root.shadowRoot);
            const walk = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
            for (let node; (node = walk.nextNode());) {
                if (!remaining--) return false;
                if (node.shadowRoot) roots.push(node.shadowRoot);
                if (!['absolute', 'fixed'].includes(getComputedStyle(node).position)) continue;
                const panel = node.getBoundingClientRect();
                if (panel.left <= box.left && panel.top <= box.top && panel.right >= box.right &&
                    panel.bottom >= box.bottom &&
                    node.checkVisibility({visibilityProperty:true, opacityProperty:true})) return false;
            }
        }
        return true;
    };
    const textFits = () => {
        const walk = document.createTreeWalker(el), range = document.createRange();
        let remaining = 1000, ancestors = 10000;
        for (let node; (node = walk.nextNode());) {
            if (!remaining--) return false;
            if (node.nodeType !== Node.TEXT_NODE || !node.data.trim()) continue;
            range.selectNodeContents(node);
            const rect = range.getBoundingClientRect();
            if (!rect.width && !rect.height) continue;
            if (rect.left < 0 || rect.top < 0 || rect.right > innerWidth || rect.bottom > innerHeight)
                return false;
            for (let box = node.parentElement; box; box = box.parentElement || box.getRootNode().host) {
                if (!ancestors--) return false;
                const style = getComputedStyle(box);
                if (style.clipPath !== 'none' || style.clip !== 'auto' || style.maskImage !== 'none' ||
                    style.opacity === '0') return false;
                if (style.overflowX === 'visible' && style.overflowY === 'visible') continue;
                const clip = box.getBoundingClientRect();
                const left = clip.left + box.clientLeft, top = clip.top + box.clientTop;
                if (style.overflowX !== 'visible' &&
                    (rect.left < left || rect.right > left + box.clientWidth)) return false;
                if (style.overflowY !== 'visible' &&
                    (rect.top < top || rect.bottom > top + box.clientHeight)) return false;
            }
        }
        return true;
    };
    const observe = target => new Promise(resolve => {
        const observer = new IntersectionObserver(([entry]) => {
            observer.disconnect();
            resolve(entry);
        }, {trackVisibility:true, delay:100});
        observer.observe(target);
    });
    const clearInDocument = (box, popover) => {
        const walk = document.createTreeWalker(document, NodeFilter.SHOW_ELEMENT);
        let elements = 0;
        for (let node; (node = walk.nextNode());) {
            if (++elements > 1000 || node.shadowRoot) return false;
            if (popover && node !== popover && node.matches(':modal,:fullscreen,:popover-open'))
                return false;
            const style = getComputedStyle(node);
            if (style.filter !== 'none' || style.transform !== 'none' || style.clipPath !== 'none' ||
                style.maskImage !== 'none' || style.boxShadow !== 'none' || style.clip !== 'auto' ||
                ['::before','::after'].some(p => getComputedStyle(node,p).content !== 'none')) return false;
            if (node.contains(el)) {
                if (style.opacity !== '1') return false;
                continue;
            }
            if (popover && (style.outlineStyle !== 'none' || style.textShadow !== 'none' ||
                style.borderImageSource !== 'none')) return false;
            const other = node.getBoundingClientRect();
            if (other.left < box.right && other.right > box.left &&
                other.top < box.bottom && other.bottom > box.top) return false;
        }
        return elements;
    };
    const entry = await observe(el);
    const box = entry.boundingClientRect, clip = entry.intersectionRect;
    if (entry.intersectionRatio !== 1 || !box.width || !box.height || !clearOfPanels(box) ||
        (text && !textFits())) return false;
    if (entry.isVisible) return true;
    const frame = window.frameElement;
    const offset = Math.max(Math.abs(box.x - clip.x), Math.abs(box.y - clip.y));
    const target = el.popoverTargetElement;
    const popover = window === top && target?.matches(':popover-open') ? target : null;
    if (!popover && (!frame || !offset || offset > 0.5)) return false;
    if (!document.contains(el) || !el.checkVisibility({opacityProperty:true, visibilityProperty:true}))
        return false;
    const elements = clearInDocument(box, popover);
    if (!elements) return false;
    if (popover) {
        const mask = getComputedStyle(popover, '::backdrop');
        if (mask.backgroundColor !== 'rgba(0, 0, 0, 0)' || mask.content !== 'normal' ||
            [mask.backgroundImage, mask.backdropFilter, mask.filter, mask.boxShadow, mask.borderStyle,
             mask.borderImageSource, mask.outlineStyle].some(value => value !== 'none')) return false;
        return {elements};
    }
    const owner = await observe(frame);
    return owner.isVisible && owner.intersectionRatio === 1 && 'fractional';
}"""


async def _all_elements_checked(page: Page, elements: int) -> bool:
    """A transparent popover backdrop masks hit tests. Count hidden shadow descendants too."""
    cdp = await page.context.new_cdp_session(page)
    try:
        await cdp.send("DOM.enable")
        found = await cdp.send("DOM.performSearch", {"query": ":is(*)"})
        return bool(found["resultCount"] == elements)
    finally:
        await cleanup(cdp.detach())


async def _uncovered(page: Page, node: ElementHandle) -> bool:
    """Check the painted target through closed shadow roots when Chromium rounds a frame edge."""
    box = await node.bounding_box()
    path = await node.evaluate(ELEMENT_PATH)
    if not box or not path or len(path) > 128:
        return False
    w, h = box["width"] / 2, box["height"] / 2
    x, y = box["x"] + w, box["y"] + h
    dx, dy = max(0, w - 2), max(0, h - 2)
    cdp = await page.context.new_cdp_session(page)
    try:
        hits: set[int] = set()
        for a, b in ((x, y), (x - dx, y), (x + dx, y), (x, y - dy), (x, y + dy)):
            point = dict(x=int(a), y=int(b), ignorePointerEventsNone=True)
            hit = await cdp.send("DOM.getNodeForLocation", point)
            hits.add(hit["backendNodeId"])
        if len(hits) != 1:
            return False
        node_id = await cdp.send("DOM.resolveNode", dict(backendNodeId=hits.pop()))
        script = "function() {return (" + ELEMENT_PATH + ")(this)}"
        call = dict(objectId=node_id["object"]["objectId"], functionDeclaration=script, returnByValue=True)
        result = await cdp.send("Runtime.callFunctionOn", call)
        return bool(result["result"].get("value") == path)
    finally:
        await cleanup(cdp.detach())


async def _visible(node: ElementHandle, *, text: bool = False) -> bool:
    with suppress(TimeoutError):
        async with asyncio.timeout(1):
            frame = await node.owner_frame()
            for _ in range(8):
                if not frame or not frame.parent_frame:
                    break
                frame = frame.parent_frame
            if not frame or frame.parent_frame:
                return False
            shown = await node.evaluate(_VISIBLE, text)
            with suppress(Error, KeyError):
                if isinstance(shown, dict):
                    return await _all_elements_checked(frame.page, shown["elements"])
                if shown == "fractional":
                    return await _uncovered(frame.page, node)
                return shown is True
    return False


async def require_visible_text(element: Locator) -> None:
    """Stop before the next step when text cannot be seen at this checkpoint."""
    async with disposed(await element.element_handle()) as node:
        if not await _visible(node, text=True):
            raise Cropped


class Checkpoint:
    _shown = False
    _target: tuple[Locator, ElementHandle, bool] | None = None
    _series: tuple[str, str, int] | None = None
    _state: int | None = None

    def requested(self, cmd: Act, batch: Batch | None, *, sampling: bool) -> bool:
        series = (cmd.run_id, batch.case, 0 if sampling else batch.attempt) if batch else None
        repeat = series is not None and self._series == series
        self._series = series if cmd.screenshot or repeat else None
        return cmd.screenshot or repeat

    async def changed(self, cmd: Act, batch: Batch | None, view: Snapshot) -> bool:
        previous, self._state = self._state, None
        self._shown = False
        if self._target:
            element, node, text = self._target
            with suppress(Error):
                self._shown = await _visible(node, text=text)
                if not self._shown or not self._series or not batch:
                    return True
                if await node.evaluate("(el,s)=>!!(el.closest(s)||el.querySelector(s))", FIELDS):
                    return True
                tree = await control_snapshot(view.page, element)
                state = (cmd.steps[0], cmd.snapshot_id, batch.revision, batch.record, view.page.url)
                self._state = hash((state, msgspec.json.encode(tree))) if tree else None
        return self._state is None or self._state != previous

    async def reveal(self, env: PageEnv, element: Locator, step: MacroStep) -> None:
        node = await element.element_handle()
        self._target = element, node, isinstance(step.value, str) and step.value.startswith("text=")
        if not await _visible(node):
            async with asyncio.timeout(1):
                await env.view.reveal_element(node)
                await env.validate([step])

    async def verified(self) -> bool:
        if not self._target:
            return True
        element, node, text = self._target
        with suppress(Error):
            return (
                self._shown
                and await _visible(node, text=text)
                and bool(await element.evaluate("(el,ref)=>el===ref", node, timeout=500))
            )
        return False

    async def release(self) -> None:
        """Drop the element handle, however the attempt ended."""
        target, self._target = self._target, None
        if target:
            with suppress(Error):
                await target[1].dispose()
