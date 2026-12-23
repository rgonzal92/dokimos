"""Observe browser events without altering requests."""

import asyncio
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from fnmatch import fnmatchcase
from typing import Any
from urllib.parse import urlsplit
from weakref import WeakSet

from playwright import async_api as pw

from dokimos.browser import _diagnostics as diag
from dokimos.browser._navigation import watch_blob
from dokimos.browser._notices import StartupNotices
from dokimos.core.config import App
from dokimos.core.sanitize import fence

IDLE = "idle, no action started"


class Monitor:
    def __init__(
        self,
        page: pw.Page,
        app: App,
        *,
        testing: bool = False,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        settle_seconds: float = 2.0,
    ):
        self.app, self._page = app, page
        self._phase, self._expiry, self._pending_401 = IDLE, "", ""
        self._verify_401 = testing
        self._clock, self._now, self._settle_seconds = clock, monotonic, settle_seconds
        self.stopped = self._closed = self._popup_pending = False
        self._errors: deque[str] = deque(maxlen=30)
        self._pending: set[pw.Request] = set()
        self._owned: WeakSet[pw.Request] = WeakSet()
        self._background: set[pw.Request] = set()
        self._loading_frames: set[pw.Frame] = set()
        self._documents: set[pw.Request] = set()
        self._opening = self._loading_phase = False
        self._active: dict[pw.Request, diag.RequestState] = {}
        self._details = diag.Diagnostics()
        self._reading: dict[pw.Request, diag.RequestState] = {}
        self._counts = diag.empty_counts()
        self._reasons: Counter[str] = Counter()
        self._unassigned: Counter[str] = Counter()
        self._executing, self._last = not testing, monotonic()
        self._changed = asyncio.Event()
        self._watched_context: pw.BrowserContext | None = None
        self._windows: pw.CDPSession | None = None
        self._notices = StartupNotices(page, app, self._approve_notice)
        self._listeners: list[tuple[Any, Any]] = [
            ("console", self._console),
            ("dialog", self._dialog),
            ("pageerror", self._page_error),
            ("request", self._start),
            ("requestfinished", self._end),
            ("requestfailed", self._end),
            ("response", self._response),
        ]
        if testing:
            self._listeners.append(("popup", self._popup))
            self._listeners.append(("download", lambda _: self._report("download")))
            self._listeners.extend([("framenavigated", self._navigation), *self._notices.listeners])
            self._listen(page.context)
            self.stopped = len(page.context.pages) > 1
        for event, handler in self._listeners:
            page.on(event, handler)

    @property
    def expired(self) -> bool:
        return bool(self._expiry)

    @property
    def unauthorized(self) -> bool:
        return bool(self._pending_401)

    def resolve_401(self, *, expired: bool) -> None:
        signal, self._pending_401 = self._pending_401, ""
        if expired:
            self._expiry = signal

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        """Date signals to this phase, then to each phase `advance` names, until the scope ends."""
        self._phase = name
        try:
            yield
        finally:
            self._phase = IDLE

    def advance(self, name: str, op: str = "") -> None:
        self._phase = name
        if op:
            self._notices.step(op)

    def take_diagnostics(self) -> diag.Diagnostics:
        taken, self._details = self._details, diag.Diagnostics()
        return taken

    def _signal(self, signal: str) -> str:
        when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(self._clock()))
        return f"{signal} during {self._phase} at {when}"

    def expire(self, signal: str) -> str:
        """Record an expiry and return the first one seen."""
        self._expiry = self._expiry or self._signal(signal)
        return self._expiry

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

    def _navigation(self, frame: pw.Frame) -> None:
        if frame == self._page.main_frame and self.app.sign_in_url(frame.url):
            self.expire("login navigation")

    async def _dialog(self, dialog: pw.Dialog) -> None:
        self._report("dialog", f"dialog {dialog.type}")
        with suppress(pw.Error):
            await dialog.dismiss()

    def _listen(self, context: pw.BrowserContext) -> None:
        context.on("page", self._extra_page)
        self._watched_context = context

    def close(self) -> None:
        self._closed = True
        targets: list[tuple[Any, Any, Any]] = [(self._page, e, h) for e, h in self._listeners]
        if self._watched_context is not None:
            targets.append((self._watched_context, "page", self._extra_page))
            self._watched_context = None
        if self._windows is not None:
            targets.append((self._windows, "Page.windowOpen", self._window_open))
            self._windows = None
        for source, event, handler in targets:
            with suppress(AttributeError, pw.Error):
                source.remove_listener(event, handler)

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

    async def run[T](self, action: Callable[[], Awaitable[T]]) -> tuple[T, diag.Drained]:
        self._executing = True
        try:
            result = await action()
            await self._notices.finish()
        finally:
            drained = self.drain()
        return result, drained

    async def watch_windows(self, page: pw.Page) -> None:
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
        return bool(
            self._pending or self._reading or self._popup_pending or self._documents or self._loading_frames
        )

    @property
    def activity(self) -> bool:
        return self.busy or bool(self._unassigned) or any(self._counts.values())

    def _window_open(self, _: object) -> None:
        self._popup_pending = True
        self.stopped = True
        self._changed.set()

    def _popup(self, child: pw.Page) -> None:
        self._popup_pending = False
        self.stopped = True
        self._changed.set()
        self._report("popup")
        watch_blob(child, lambda: self._report("popup_blob_seen"))

    def take_documents(self) -> dict[str, int]:
        keys = ("unassigned_popup", "unassigned_download", "unassigned_popup_blob_seen")
        return {k: self._unassigned.pop(k) for k in keys if k in self._unassigned}

    def take_unassigned(self) -> dict[str, int]:
        taken = dict(self._unassigned)
        self._unassigned.clear()
        return taken

    def checkpoint(self) -> diag.Drained:
        pending = len(self._background)
        self._background.clear()
        drained = self.drain()
        drained.counts["incomplete_requests"] = pending
        return drained._replace(counts={k: v for k, v in drained.counts.items() if v})

    def _report(self, kind: str, text: str | None = None, n: int = 1) -> None:
        if not self._executing:
            self._unassigned["unassigned_" + kind] += n
            return
        self._counts[kind] = self._counts.get(kind, 0) + n
        if text is not None:
            self._errors.append(fence(text, 3, 300))

    def _label(self) -> str:
        if not self._executing:
            return "background"
        return "page load" if self._loading_phase else self._phase.split(",")[0]

    def _collect(self, url: str) -> bool:
        if not self._verify_401 or self.expired or not isinstance(url, str):
            return False
        return self.app.allowed(url) and not self.app.sign_in_url(url)

    def _page_error(self, error: pw.Error) -> None:
        self._report("page", "pageerror")
        if self._collect(self._page.url):
            self._details.page_error(
                "page" if self._executing else "unassigned_page",
                int(self._clock() * 1000),
                self._label(),
                error,
            )

    def _network(self, request: pw.Request, state: diag.RequestState, reason: str, detail: str = "") -> None:
        if not self._collect(request.url):
            return
        kind = "graphql" if state.graph else "http"
        if request not in self._owned:
            kind = "unassigned_" + kind
        self._details.network(request, int(self._clock() * 1000), state, kind, reason, detail)

    def _console(self, msg: pw.ConsoleMessage) -> None:
        # Chrome also logs HTTP failures, including ignored ones, without a URL.
        if msg.type == "error" and (msg.args or not msg.text.startswith("Failed to load resource:")):
            self._report("console", "console.error")
            if self._collect(self._page.url):
                grant = self._notices.identify(msg) if self._executing else ""
                kind = "console" if self._executing else "unassigned_console"
                row = self._details.console(kind, int(msg.timestamp), self._label(), msg, grant)
                if grant:
                    self._notices.check(msg, row)

    def _approve_notice(self, row: diag.Detail) -> None:
        self._counts["console"] -= 1
        self._report("approved_notice")
        row["kind"] = "notice"
        console = fence("console.error", 3, 300)
        with suppress(ValueError):
            self._errors.remove(console)
        if self._counts["console"] and console not in self._errors:
            self._errors.append(console)

    def _child_document(self, request: pw.Request) -> bool:
        if request.resource_type != "document" or not self.app.allowed(request.url):
            return False
        try:
            return request.frame != self._page.main_frame
        except pw.Error:
            return True

    def _start(self, request: pw.Request) -> None:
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
        previous = request.redirected_from
        assigned = self._executing and (previous is None or previous in self._owned)
        if assigned:
            self._loading_phase |= request.resource_type == "document"
            self._owned.add(request)
            if self._child_document(request):
                self._documents.add(request)
                self._changed.set()
        self._active[request] = diag.RequestState(graph, int(self._clock() * 1000), self._label())
        if fetch:
            self._pending.add(request)
            if not assigned:
                self._background.add(request)
            self._last = self._now()
            self._changed.set()
        if graph:
            if assigned:
                self._counts["graphql_incomplete"] += 1
                if self._opening or self._documents:
                    self._report("graphql_during_load")
            else:
                self._unassigned["unassigned_graphql"] += 1

    def _end(self, request: pw.Request) -> None:
        state = self._active.pop(request, None)
        if request in self._documents:
            self._documents.remove(request)
            if not request.failure and not request.redirected_to:
                try:
                    self._loading_frames.add(request.frame)
                    self._opening = True
                except pw.Error:
                    self._report("frame_load_incomplete")
            self._changed.set()
        if request in self._pending:
            self._pending.remove(request)
            self._background.discard(request)
            self._last = self._now()
            self._changed.set()
        if not state:
            return
        if request.failure:
            self._network(request, state, "transport failure", "")
        if state.graph:
            if request in self._owned and not state.responded:
                self._reasons["failed"] += 1
        elif request.resource_type in {"fetch", "xhr"} and request.failure not in (None, "net::ERR_ABORTED"):
            self._http(request)

    def _http(self, request: pw.Request, status: int | None = None) -> None:
        signal = f"HTTP {status or 'transport failure'} {diag.endpoint(request)}"
        if request in self._owned:
            self._report("http" if status else "http_failed", signal)
        else:
            self._unassigned["unassigned_http"] += 1
            self._errors.append(fence(f"unassigned {signal}"))

    def _unauthorized(self) -> None:
        if not self._verify_401:
            self.expire("HTTP 401")
        elif not self._pending_401:
            self._pending_401 = self._signal("HTTP 401")

    async def _response(self, response: pw.Response) -> None:
        request = response.request
        first_party = self.app.allowed(response.url)
        if first_party and response.status == 401:
            self._unauthorized()
        elif request.resource_type == "document" and 300 <= response.status < 400:
            with suppress(pw.Error):
                if response.frame == self._page.main_frame and self.app.sign_in_url(response.url):
                    self.expire("login redirect")
        if not (state := self._active.get(request)):
            return
        state.responded = True
        state.status = response.status
        mime = response.headers.get("content-type", "").lower()
        if "text/event-stream" in mime:
            self._end(request)
        if response.status >= 500 or (first_party and response.status >= 400):
            self._http(request, response.status)
            if not state.graph:
                self._network(request, state, "HTTP failure")
        if state.graph:
            if request not in self._owned and request not in self._background:
                return
            await self._read_graphql(response, mime, state)

    async def _read_graphql(self, response: pw.Response, mime: str, state: diag.RequestState) -> None:
        request = response.request
        owned = request in self._owned
        if not mime.partition(";")[0].strip().endswith(("/json", "+json")):
            self._network(request, state, "unsupported_content")
            if owned:
                self._reasons["unsupported_content"] += 1
            return
        counts = self._counts
        self._reading[request] = state
        self._changed.set()
        try:
            body = await response.json()
        except (pw.Error, ValueError):
            if counts is self._counts:
                self._network(request, state, "unreadable_json")
                if owned:
                    self._reasons["unreadable_json"] += 1
            return
        finally:
            self._reading.pop(request, None)
            self._changed.set()
        if counts is not self._counts:
            return
        outcome = diag.graphql_outcome(body)
        self._graph_detail(request, state, outcome, owned)
        if not owned:
            return
        if outcome is None:
            self._reasons["unexpected_shape"] += 1
            return
        counts["graphql_incomplete"] -= 1
        counts["graphql_checked"] += 1
        if errors := outcome[0]:
            signal = f"GraphQL HTTP {response.status} {diag.endpoint(request)} ({errors} errors)"
            self._report("graphql_errors", signal, errors)

    def _graph_detail(
        self, request: pw.Request, state: diag.RequestState, outcome: tuple[int, str] | None, owned: bool
    ) -> None:
        if outcome is None:
            self._network(request, state, "unexpected_shape")
        elif outcome[0] or not owned or state.status >= 400:
            self._network(request, state, "errors" if outcome[0] else "response", outcome[1])

    async def settle(self) -> None:
        start = self._now()
        deadline = start + self._settle_seconds
        while True:
            now = self._now()
            remaining = deadline - now
            if remaining <= 0:
                if self._documents or self._loading_frames:
                    self._report("frame_load_incomplete")
                return
            self._changed.clear()
            if self._loading_frames:
                frame = self._loading_frames.pop()
                try:
                    await frame.wait_for_load_state("load", timeout=remaining * 1000)
                except pw.Error:
                    if not frame.is_detached():
                        self._report("frame_load_incomplete")
                self._last = self._now()
                continue
            if (
                self._documents
                or self._popup_pending
                or not self._owned.isdisjoint(self._pending | self._reading.keys())
            ):
                timeout = remaining
            else:
                quiet_left = 0.05 - (now - max(start, self._last))
                if quiet_left <= 0:
                    self._opening = self._loading_phase = False
                    return
                timeout = min(remaining, quiet_left)
            with suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), timeout)

    def drain(self) -> diag.Drained:
        if self._documents or self._loading_frames:
            self._counts["frame_load_incomplete"] = 1
        self._executing = False
        self._notices.drain()
        self._loading_frames.clear()
        self._documents.clear()
        self._opening = self._loading_phase = False
        pending = 0
        for request in self._pending.intersection(self._owned):
            state = self._active[request]
            if not state.graph:
                pending += 1
            elif not state.responded:
                self._reasons["pending"] += 1
        if pending:
            self._counts["incomplete_requests"] = pending
        self._reasons["reading"] = len(self._reading.keys() & self._owned)
        for request in self._pending | self._reading.keys():
            reading = request in self._reading
            state = self._reading[request] if reading else self._active[request]
            self._network(request, state, "reading at cutoff" if reading else "pending at cutoff")
        self._owned.clear()
        self._reasons["unknown"] = self._counts["graphql_incomplete"] - self._reasons.total()
        self._counts.update({f"incomplete_{key}": n for key, n in self._reasons.items() if n > 0})
        self._counts.update(self._unassigned)
        result = diag.Drained(tuple(self._errors), self._counts, self.take_diagnostics())
        self._counts = diag.empty_counts()
        self._unassigned.clear()
        self._reasons.clear()
        self._errors.clear()
        return result
