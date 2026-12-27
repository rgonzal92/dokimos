"""Keep a browser checkpoint tied to the verified live control."""

import asyncio
from contextlib import suppress

import msgspec
from playwright.async_api import ElementHandle, Error, Locator

from dokimos.browser._env import PageEnv
from dokimos.browser._handles import FIELDS, control_snapshot
from dokimos.browser._snapshot import Snapshot
from dokimos.core.models import Act, MacroStep
from dokimos.core.report import Batch

_VISIBLE = """(el, text) => new Promise(resolve => {
    const textFits = () => {
        const walk = document.createTreeWalker(el), seen = new Set();
        let remaining = 1000;
        for (let node; (node = walk.nextNode());) {
            if (!remaining--) return false;
            if (node.nodeType !== Node.TEXT_NODE || !node.data.trim()) continue;
            for (let box = node.parentElement; box && !seen.has(box); box = box.parentElement) {
                seen.add(box);
                const style = getComputedStyle(box);
                if ((style.overflowX !== 'visible' && box.scrollWidth > box.clientWidth) ||
                    (style.overflowY !== 'visible' && box.scrollHeight > box.clientHeight)) return false;
                if (box === el) break;
            }
        }
        return true;
    };
    const observer = new IntersectionObserver(([entry]) => {
        observer.disconnect();
        const {width, height} = entry.boundingClientRect;
        resolve(entry.isVisible && entry.intersectionRatio === 1 && width > 0 && height > 0 &&
            (!text || textFits()));
    }, {trackVisibility:true, delay:100});
    observer.observe(el);
})"""


async def _visible(node: ElementHandle, *, text: bool = False) -> bool:
    with suppress(TimeoutError):
        async with asyncio.timeout(1):
            frame = await node.owner_frame()
            for _ in range(8):
                if not frame or not frame.parent_frame:
                    break
                frame = frame.parent_frame
            return bool(frame and not frame.parent_frame and await node.evaluate(_VISIBLE, text))
    return False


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
