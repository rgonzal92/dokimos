"""Notice when a frame holds another document than the one that was read."""

import asyncio
from collections.abc import Callable
from contextlib import suppress

from playwright.async_api import Error, Frame, JSHandle, Page


class DocumentWatch:
    """Report a replaced document once it is checked, and a detached frame at once."""

    def __init__(self, page: Page) -> None:
        self._page = page
        self._handles: dict[Frame, JSHandle] = {}
        self._pending: set[Frame] = set()
        self._navigated = False
        self.on_replaced: Callable[[Frame], None] = lambda frame: None
        page.on("framenavigated", self._pending.add)
        page.on("framedetached", self._detach)

    @property
    def navigated(self) -> bool:
        """Whether any frame navigated since `settled`, even within its document."""
        return self._navigated or bool(self._pending)

    def settled(self) -> None:
        """Start again after a Snapshot. A navigation during its read still counts."""
        self._navigated = False

    async def watch(self, frame: Frame) -> None:
        if frame not in self._handles:
            self._handles[frame] = await frame.evaluate_handle("document")

    async def check(self) -> None:
        """Keep Refs on history updates while rejecting replaced documents (ADR-0004)."""
        while self._pending:
            self._navigated = True
            frame = self._pending.pop()
            if handle := self._handles.get(frame):
                try:
                    if await handle.evaluate("doc => doc === document"):
                        continue
                except asyncio.CancelledError:
                    self._pending.add(frame)
                    raise
                except Error:
                    pass
            self._handles.pop(frame, None)
            self.on_replaced(frame)

    def _detach(self, frame: Frame) -> None:
        self._pending.discard(frame)
        self._handles.pop(frame, None)
        self.on_replaced(frame)

    async def close(self) -> None:
        with suppress(AttributeError, Error):
            self._page.remove_listener("framenavigated", self._pending.add)
            self._page.remove_listener("framedetached", self._detach)
        for handle in self._handles.values():
            with suppress(Error):
                await handle.dispose()
        self._handles.clear()
