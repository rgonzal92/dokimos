"""Observe browser events without altering requests."""

import asyncio
import time
from collections import Counter, deque
from fnmatch import fnmatchcase
from urllib.parse import urlsplit

from playwright.async_api import CDPSession, ConsoleMessage, Error, Frame, Page, Request, Response

from dokimos.core.config import App
from dokimos.core.sanitize import fence


def _graphql_errors(body: object) -> int | None:
    items = body if isinstance(body, list) else [body]
    errors = 0
    for item in items:
        if not isinstance(item, dict) or not ("data" in item or "errors" in item):
            return None
        if item.get("data") is not None and not isinstance(item["data"], dict):
            return None
        if not isinstance(item.get("errors", []), list):
            return None
        errors += len(item.get("errors", []))
    return errors if items else None


class Monitor:
    def __init__(self, page: Page, app: App, *, testing: bool = False):
        self.app = app
        self.expired = False
        self.errors: deque[str] = deque(maxlen=30)
        self.pending: set[Request] = set()
        self.reading: set[Request] = set()
        self.active: dict[Request, bool] = {}
        self.counts = self._empty()
        self.reasons: Counter[str] = Counter()
        self.unassigned: Counter[str] = Counter()
        self.executing = not testing
        self.stopped = False
        self.windows: CDPSession | None = None
        self.last = time.monotonic()
        page.on("console", self._console)
        page.on("pageerror", lambda error: self._report("page", f"pageerror {error.message}"))
        page.on("request", self._start)
        page.on("requestfinished", self._end)
        page.on("requestfailed", self._end)
        page.on("response", self._response)
        if testing:
            page.on("popup", self._popup)
            page.on("download", lambda _: self._document("download"))
            self.context = page.context
            self.listen()
            self.stopped = len(page.context.pages) > 1

    def listen(self) -> None:
        self.context.on("page", self._extra_page)
        self.listening = True

    def close(self) -> None:
        if self.listening:
            self.context.remove_listener("page", self._extra_page)
            self.listening = False

    @staticmethod
    def _empty() -> dict[str, int]:
        return dict(console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)

    async def watch_windows(self, page: Page) -> None:
        if self.windows is None:
            # Chrome signals the request before Playwright can confirm the popup's first response.
            windows = await page.context.new_cdp_session(page)
            windows.on("Page.windowOpen", self._extra_page)
            await windows.send("Page.enable")
            self.windows = windows

    def _extra_page(self, _: object) -> None:
        self.stopped = True

    def _popup(self, child: Page) -> None:
        self.stopped = True
        self._document("popup")

        def detach(_: Page) -> None:
            child.remove_listener("framenavigated", observe)
            child.remove_listener("close", detach)

        def observe(frame: Frame) -> None:
            if frame is child.main_frame and frame.url.startswith("blob:"):
                detach(child)
                self._document("popup_blob_seen")

        # An immediate blob can already be loaded. A blank popup can navigate after the reply.
        child.on("framenavigated", observe)
        child.on("close", detach)
        observe(child.main_frame)

    def _document(self, event: str) -> None:
        if self.executing:
            self.counts[event] = self.counts.get(event, 0) + 1
        else:
            self.unassigned["unassigned_" + event] += 1

    def take_documents(self) -> dict[str, int]:
        keys = ("unassigned_popup", "unassigned_download", "unassigned_popup_blob_seen")
        return {k: self.unassigned.pop(k) for k in keys if k in self.unassigned}

    def _report(self, kind: str, text: str, n: int = 1) -> None:
        self.counts[kind] += n
        self.errors.append(fence(text, 3, 300))

    def _console(self, message: ConsoleMessage) -> None:
        # Chrome also logs HTTP failures, including ignored ones, without a URL.
        if message.type == "error" and not message.text.startswith("Failed to load resource:"):
            self._report("console", f"console.error {message.text}")

    def _start(self, request: Request) -> None:
        path = urlsplit(request.url).path
        if any(fnmatchcase(path, p) for p in self.app.ignore_noise):
            return
        fetch = request.resource_type in {"fetch", "xhr"}
        graph = (
            fetch
            and request.method != "OPTIONS"
            and self.app.allowed(request.url)
            and ("graphql" in path.lower() or path in self.app.graphql_paths)
        )
        if graph and not self.executing:
            self.unassigned["unassigned_graphql"] += 1
            graph = False
        self.active[request] = graph
        self.counts["graphql_incomplete"] += int(graph)
        if fetch:
            self.pending.add(request)
            self.last = time.monotonic()

    def _end(self, request: Request) -> None:
        if self.active.pop(request, None):
            self.reasons["failed"] += 1
        if request in self.pending:
            self.pending.remove(request)
            self.last = time.monotonic()

    async def _response(self, response: Response) -> None:
        request = response.request
        first_party = self.app.allowed(response.url)
        if first_party and response.status == 401:
            self.expired = True
        graph = self.active.pop(request, None)
        if graph is None:
            return
        mime = response.headers.get("content-type", "").lower()
        if "text/event-stream" in mime:
            self._end(request)
        path = urlsplit(response.url).path
        if response.status >= 500 or (first_party and response.status >= 400):
            self._report("http", f"HTTP {response.status} {request.method} {path}")
        if not graph:
            return
        if not mime.partition(";")[0].strip().endswith(("/json", "+json")):
            self.reasons["unsupported_content"] += 1
            return
        counts = self.counts
        self.reading.add(request)
        try:
            body = await response.json()
        except (Error, ValueError):
            if counts is self.counts:
                self.reasons["unreadable_json"] += 1
            return
        finally:
            self.reading.discard(request)
        if counts is not self.counts:
            return
        errors = _graphql_errors(body)
        if errors is None:
            self.reasons["unexpected_shape"] += 1
            return
        counts["graphql_incomplete"] -= 1
        counts["graphql_checked"] += 1
        if errors:
            self._report("graphql_errors", f"GraphQL {path} ({errors} errors)", errors)

    async def settle(self) -> None:
        start = time.monotonic()
        while time.monotonic() - start < 2:
            quiet = time.monotonic() - max(start, self.last)
            awaiting_popup = self.stopped and "popup" not in self.counts
            if not awaiting_popup and not self.pending and not self.reading and quiet >= 0.05:
                return
            await asyncio.sleep(0.01)

    def drain(self) -> tuple[tuple[str, ...], dict[str, int]]:
        self.executing = False
        self.reasons["pending"] = sum(self.active.values())
        self.reasons["reading"] = len(self.reading)
        self.reasons["unknown"] = self.counts["graphql_incomplete"] - self.reasons.total()
        self.counts.update({f"incomplete_{key}": n for key, n in self.reasons.items() if n > 0})
        self.counts.update(self.unassigned)
        result = tuple(self.errors), self.counts
        self.counts = self._empty()
        self.unassigned.clear()
        self.reasons.clear()
        self.active.clear()
        self.pending.clear()
        self.reading.clear()
        self.errors.clear()
        return result
