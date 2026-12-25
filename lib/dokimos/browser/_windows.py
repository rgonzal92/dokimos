"""Track unexpected tabs and popup lifetimes independently of navigation."""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

from playwright import async_api as pw


class Windows:
    def __init__(
        self, page: pw.Page, testing: bool, changed: asyncio.Event, report: Callable[[str], None]
    ) -> None:
        self._page, self._changed, self._report = page, changed, report
        self.stopped = self._closed = self.pending = False
        self._watched_context: pw.BrowserContext | None = None
        self._cdp: pw.CDPSession | None = None
        if testing:
            self._listen(page.context)
            self.stopped = len(page.context.pages) > 1

    async def verification_tab(self) -> pw.Page:
        context = self._page.context
        opened: list[pw.Page] = []
        with self.paused():
            context.on("page", opened.append)
            tab = None
            try:
                tab = await context.new_page()
                return tab
            finally:
                context.remove_listener("page", opened.append)
                self.stopped |= any(page != tab for page in opened)

    def _listen(self, context: pw.BrowserContext) -> None:
        context.on("page", self._extra_page)
        self._watched_context = context

    def close(self) -> None:
        self._closed = True
        if self._watched_context is not None:
            with suppress(AttributeError, pw.Error):
                self._watched_context.remove_listener("page", self._extra_page)
            self._watched_context = None
        if self._cdp is not None:
            with suppress(AttributeError, pw.Error):
                self._cdp.remove_listener("Page.windowOpen", self._window_open)
            self._cdp = None

    @contextmanager
    def paused(self) -> Iterator[None]:
        context = self._watched_context
        if context is not None:
            context.remove_listener("page", self._extra_page)
            self._watched_context = None
        try:
            yield
        finally:
            if context is not None and not self._closed:
                self._listen(context)

    async def watch_windows(self, page: pw.Page) -> None:
        if self._cdp is None:
            # Chrome signals the request before Playwright can confirm the popup's first response.
            windows = await page.context.new_cdp_session(page)
            windows.on("Page.windowOpen", self._window_open)
            await windows.send("Page.enable")
            self._cdp = windows

    def _extra_page(self, _: object) -> None:
        self.stopped = True

    def _window_open(self, _: object) -> None:
        self.pending = True
        self.stopped = True
        self._changed.set()

    def popup(self, child: pw.Page) -> None:
        self.pending = False
        self.stopped = True
        self._changed.set()
        self._report("popup")
        _watch_blob(child, lambda: self._report("popup_blob_seen"))


def _watch_blob(child: pw.Page, seen: Callable[[], None]) -> None:
    """Call `seen` once if this popup shows a blob, now or after a later navigation."""

    def detach(_: pw.Page) -> None:
        child.remove_listener("framenavigated", observe)
        child.remove_listener("close", detach)

    def observe(frame: pw.Frame) -> None:
        if frame is child.main_frame and frame.url.startswith("blob:"):
            detach(child)
            seen()

    # An immediate blob can already be loaded. A blank popup can navigate after the reply.
    child.on("framenavigated", observe)
    child.on("close", detach)
    observe(child.main_frame)
