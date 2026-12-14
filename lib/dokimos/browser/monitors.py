"""Observe browser events without altering requests."""

import asyncio
import time
from collections import deque
from fnmatch import fnmatchcase
from urllib.parse import urlsplit

from playwright.async_api import ConsoleMessage, Error, Page, Request, Response

from dokimos.core.config import App
from dokimos.core.sanitize import fence


class Monitor:
    def __init__(self, page: Page, app: App):
        self.app = app
        self.expired = False
        self.errors: deque[str] = deque(maxlen=30)
        self.pending: set[Request] = set()
        self.reading: set[Request] = set()
        self.active: dict[Request, bool] = {}
        self.counts: dict[str, int] = {}
        self.drain()
        self.last = time.monotonic()
        page.on("console", self._console)
        page.on("pageerror", lambda error: self._report("page", f"pageerror {error.message}"))
        page.on("request", self._start)
        page.on("requestfinished", self._end)
        page.on("requestfailed", self._end)
        page.on("response", self._response)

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
        self.active[request] = graph
        self.counts["graphql_incomplete"] += int(graph)
        if fetch:
            self.pending.add(request)
            self.last = time.monotonic()

    def _end(self, request: Request) -> None:
        self.active.pop(request, None)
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
        if graph and mime.partition(";")[0].strip().endswith(("/json", "+json")):
            counts = self.counts
            self.reading.add(request)
            try:
                body = await response.json()
                items = body if isinstance(body, list) else [body]
                if counts is not self.counts or not items:
                    return
                errors = 0
                for item in items:
                    if not isinstance(item, dict) or not ("data" in item or "errors" in item):
                        return
                    if item.get("data") is not None and not isinstance(item["data"], dict):
                        return
                    if not isinstance(item.get("errors", []), list):
                        return
                    errors += len(item.get("errors", []))
                counts["graphql_incomplete"] -= 1
                counts["graphql_checked"] += 1
                if errors:
                    self._report("graphql_errors", f"GraphQL {path} ({errors} errors)", errors)
            except (Error, ValueError):
                pass
            finally:
                self.reading.discard(request)

    async def settle(self) -> None:
        start = time.monotonic()
        while time.monotonic() - start < 2:
            quiet = time.monotonic() - max(start, self.last)
            if not self.pending and not self.reading and quiet >= 0.05:
                return
            await asyncio.sleep(0.01)

    def drain(self) -> tuple[tuple[str, ...], dict[str, int]]:
        result = tuple(self.errors), self.counts
        self.counts = dict(
            console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0
        )
        self.active.clear()
        self.pending.clear()
        self.reading.clear()
        self.errors.clear()
        return result
