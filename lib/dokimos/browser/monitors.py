"""Observe browser events without altering requests."""

import asyncio
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from fnmatch import fnmatchcase
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import (
    BrowserContext,
    CDPSession,
    ConsoleMessage,
    Error,
    Frame,
    Page,
    Request,
    Response,
)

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


def activity_summary(counts: Mapping[str, int]) -> str:
    """Name each count of background activity in a stable order, as both browser hosts report it."""
    return " ".join(f"{kind}={n}" for kind, n in sorted(counts.items()))


class Monitor:
    def __init__(self, page: Page, app: App, *, testing: bool = False):
        self.app, self._page = app, page
        self.expired = self.stopped = self._listening = self._closed = self._popup_pending = False
        self._errors: deque[str] = deque(maxlen=30)
        self._pending: set[Request] = set()
        self._reading: set[Request] = set()
        self._active: dict[Request, bool] = {}
        self._counts = self._empty()
        self._reasons: Counter[str] = Counter()
        self._unassigned: Counter[str] = Counter()
        self._executing, self._last = not testing, time.monotonic()
        self._changed = asyncio.Event()
        self._context: BrowserContext | None = None
        self._windows: CDPSession | None = None
        self._listeners: list[tuple[Any, Any]] = [
            ("console", self._console),
            ("pageerror", self._on_pageerror),
            ("request", self._start),
            ("requestfinished", self._end),
            ("requestfailed", self._end),
            ("response", self._response),
            *((("popup", self._popup), ("download", self._on_download)) if testing else ()),
        ]
        if testing:
            self._context = page.context
            self._listen()
            self.stopped = len(page.context.pages) > 1
        for event, handler in self._listeners:
            page.on(event, handler)

    def _on_pageerror(self, error: Any) -> None:
        self._report("page", f"pageerror {error.message}")

    def _on_download(self, _: object) -> None:
        self._document("download")

    def _listen(self) -> None:
        if self._context is not None and not self._listening and not self._closed:
            self._context.on("page", self._extra_page)
            self._listening = True

    def close(self) -> None:
        self._closed = True
        targets: list[tuple[Any, Any, Any]] = [(self._page, e, h) for e, h in self._listeners]
        if self._listening and self._context is not None:
            targets.append((self._context, "page", self._extra_page))
            self._listening = False
        if self._windows is not None:
            targets.append((self._windows, "Page.windowOpen", self._window_open))
            self._windows = None
        for source, event, handler in targets:
            with suppress(AttributeError, Error):
                source.remove_listener(event, handler)

    @contextmanager
    def paused(self) -> Iterator[None]:
        was_listening = self._listening
        if was_listening and self._context is not None:
            self._context.remove_listener("page", self._extra_page)
            self._listening = False
        try:
            yield
        finally:
            if was_listening:
                self._listen()

    async def run[T](self, action: Callable[[], Awaitable[T]]) -> tuple[T, tuple[str, ...], dict[str, int]]:
        self._executing = True
        try:
            result = await action()
        finally:
            errors, counts = self.drain()
        return result, errors, counts

    @staticmethod
    def _empty() -> dict[str, int]:
        return dict(console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)

    async def watch_windows(self, page: Page) -> None:
        if self._windows is None:
            # Chrome signals the request before Playwright can confirm the popup's first response.
            windows = await page.context.new_cdp_session(page)
            windows.on("Page.windowOpen", self._window_open)
            await windows.send("Page.enable")
            self._windows = windows

    def _extra_page(self, _: object) -> None:
        self.stopped = True

    @property
    def busy(self) -> bool:
        return bool(self._pending or self._reading or self._popup_pending)

    def _window_open(self, _: object) -> None:
        self._popup_pending = True
        self.stopped = True
        self._changed.set()

    def _popup(self, child: Page) -> None:
        self._popup_pending = False
        self.stopped = True
        self._changed.set()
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
        if self._executing:
            self._counts[event] = self._counts.get(event, 0) + 1
        else:
            self._unassigned["unassigned_" + event] += 1

    def take_documents(self) -> dict[str, int]:
        keys = ("unassigned_popup", "unassigned_download", "unassigned_popup_blob_seen")
        return {k: self._unassigned.pop(k) for k in keys if k in self._unassigned}

    def take_unassigned(self) -> dict[str, int]:
        taken = dict(self._unassigned)
        self._unassigned.clear()
        return taken

    def checkpoint(self) -> dict[str, int]:
        pending = len(self._pending | self._reading)
        _, counts = self.drain()
        summary = {k: v for k, v in counts.items() if v}
        if pending:
            summary["incomplete_requests"] = summary.get("incomplete_requests", 0) + pending
        return summary

    def _report(self, kind: str, text: str, n: int = 1) -> None:
        self._counts[kind] += n
        self._errors.append(fence(text, 3, 300))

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
        if graph and not self._executing:
            self._unassigned["unassigned_graphql"] += 1
            graph = False
        self._active[request] = graph
        self._counts["graphql_incomplete"] += int(graph)
        if fetch:
            self._pending.add(request)
            self._last = time.monotonic()
            self._changed.set()

    def _end(self, request: Request) -> None:
        if self._active.pop(request, None):
            self._reasons["failed"] += 1
        if request in self._pending:
            self._pending.remove(request)
            self._last = time.monotonic()
            self._changed.set()

    async def _response(self, response: Response) -> None:
        request = response.request
        first_party = self.app.allowed(response.url)
        if first_party and response.status == 401:
            self.expired = True
        graph = self._active.pop(request, None)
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
            self._reasons["unsupported_content"] += 1
            return
        counts = self._counts
        self._reading.add(request)
        self._changed.set()
        try:
            body = await response.json()
        except (Error, ValueError):
            if counts is self._counts:
                self._reasons["unreadable_json"] += 1
            return
        finally:
            self._reading.discard(request)
            self._changed.set()
        if counts is not self._counts:
            return
        errors = _graphql_errors(body)
        if errors is None:
            self._reasons["unexpected_shape"] += 1
            return
        counts["graphql_incomplete"] -= 1
        counts["graphql_checked"] += 1
        if errors:
            self._report("graphql_errors", f"GraphQL {path} ({errors} errors)", errors)

    async def settle(self) -> None:
        start = time.monotonic()
        deadline = start + 2.0
        while True:
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                return
            self._changed.clear()
            if not self._popup_pending and not self._pending and not self._reading:
                quiet_left = 0.05 - (now - max(start, self._last))
                if quiet_left <= 0:
                    return
                timeout = min(remaining, quiet_left)
            else:
                timeout = remaining
            with suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), timeout)

    def drain(self) -> tuple[tuple[str, ...], dict[str, int]]:
        self._executing = False
        self._reasons["pending"] = sum(self._active.values())
        self._reasons["reading"] = len(self._reading)
        self._reasons["unknown"] = self._counts["graphql_incomplete"] - self._reasons.total()
        self._counts.update({f"incomplete_{key}": n for key, n in self._reasons.items() if n > 0})
        self._counts.update(self._unassigned)
        result = tuple(self._errors), self._counts
        self._counts = self._empty()
        self._unassigned.clear()
        self._reasons.clear()
        self._active.clear()
        self._pending.clear()
        self._reading.clear()
        self._errors.clear()
        return result
