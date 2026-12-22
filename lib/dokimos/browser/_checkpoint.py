"""Keep a browser checkpoint tied to the verified live control."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import msgspec
from playwright.async_api import ElementHandle, Error, Locator

from dokimos.browser.snapshot import Snapshot
from dokimos.core.models import Act, MacroStep
from dokimos.core.report import Batch

FIELDS = "input,textarea,select,option,[contenteditable],[role=textbox],[role=spinbutton]"


@asynccontextmanager
async def disposed(handle: ElementHandle) -> AsyncIterator[ElementHandle]:
    try:
        yield handle
    finally:
        with suppress(Error):
            await handle.dispose()


_VISIBLE = """(el, child) => {
    if (!el.checkVisibility({opacityProperty:true,visibilityProperty:true})) return null;
    const box = el.getBoundingClientRect();
    const [x,y,w,h] = child
        ? [box.left+el.clientLeft+child[0], box.top+el.clientTop+child[1], child[2], child[3]]
        : [box.left, box.top, box.width, box.height];
    if (w <= 0 || h <= 0 || x < 0 || y < 0 || x+w > innerWidth || y+h > innerHeight) return null;
    const dx = Math.min(2,w/2), dy = Math.min(2,h/2);
    const hits = [[x+w/2,y+h/2],[x+w/2,y+dy],[x+w/2,y+h-dy],[x+dx,y+h/2],[x+w-dx,y+h/2]];
    return hits.every(([a,b]) => el.contains(document.elementFromPoint(a,b))) ? [x,y,w,h] : null;
}"""


async def _visible(node: ElementHandle) -> bool:
    with suppress(TimeoutError):
        async with asyncio.timeout(1):
            box = await node.evaluate(_VISIBLE)
            frame = await node.owner_frame()
            for _ in range(8):
                if not box or not frame or not frame.parent_frame:
                    break
                async with disposed(await frame.frame_element()) as owner:
                    box = await owner.evaluate(_VISIBLE, box)
                frame = frame.parent_frame
            return bool(box and frame and not frame.parent_frame)
    return False


class Checkpoint:
    _shown = False
    _target: tuple[Locator, ElementHandle] | None = None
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
            element, node = self._target
            with suppress(Error):
                self._shown = await _visible(node)
                if not self._shown or not self._series or not batch:
                    return True
                if await node.evaluate("(el,s)=>!!(el.closest(s)||el.querySelector(s))", FIELDS):
                    return True
                tree = await element.aria_snapshot_json(mode="ai", timeout=500)
                if batch.row or batch.frame:
                    await view.page.aria_snapshot_json(mode="ai")
                state = (cmd.steps[0], cmd.snapshot_id, batch.revision, batch.record, view.page.url)
                self._state = hash((state, msgspec.json.encode(tree))) if tree else None
        return self._state is None or self._state != previous

    async def reveal(self, view: Snapshot, element: Locator, step: MacroStep) -> None:
        node = await element.element_handle()
        self._target = element, node
        if not await _visible(node):
            async with asyncio.timeout(1):
                await view.reveal_element(node)
                await view.validate([step])

    async def verified(self) -> bool:
        if not self._target:
            return True
        element, node = self._target
        with suppress(Error):
            return (
                self._shown
                and await _visible(node)
                and bool(await element.evaluate("(el,ref)=>el===ref", node, timeout=500))
            )
        return False

    async def release(self) -> None:
        """Drop the element handle, however the attempt ended."""
        target, self._target = self._target, None
        if target:
            with suppress(Error):
                await target[1].dispose()
