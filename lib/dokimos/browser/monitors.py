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
        self.last = time.monotonic()
        page.on("console", self._console)
        page.on("pageerror", lambda error: self._report(f"pageerror {error.message}"))
        page.on("request", self._start)
        page.on("requestfinished", self._end)
        page.on("requestfailed", self._end)
        page.on("response", self._response)

    def _report(self, text: str) -> None:
        self.errors.append(fence(text, 3, 300))

    def _console(self, message: ConsoleMessage) -> None:
        # Chrome also logs HTTP failures, including ignored ones, without a URL.
        if message.type == "error" and not message.text.startswith("Failed to load resource:"):
            self._report(f"console.error {message.text}")

    def _start(self, request: Request) -> None:
        if request.resource_type in {"fetch", "xhr"}:
            self.pending.add(request)
            self.last = time.monotonic()

    def _end(self, request: Request) -> None:
        if request in self.pending:
            self.pending.remove(request)
            self.last = time.monotonic()

    async def _response(self, response: Response) -> None:
        request = response.request
        mime = response.headers.get("content-type", "")
        if "text/event-stream" in mime:
            self._end(request)
        path = urlsplit(response.url).path
        first_party = self.app.allowed(response.url)
        if first_party and response.status == 401:
            self.expired = True
        if any(fnmatchcase(path, pattern) for pattern in self.app.ignore_noise):
            return
        if response.status >= 500 or (first_party and response.status >= 400):
            self._report(f"HTTP {response.status} {request.method} {path}")
        if "graphql" in path.lower() and "json" in mime:
            self.reading.add(request)
            try:
                body = await response.json()
                for item in body if isinstance(body, list) else [body]:
                    errors = item.get("errors") if isinstance(item, dict) else None
                    if isinstance(errors, list) and errors:
                        self._report(f"GraphQL {path} ({len(errors)} errors)")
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

    def drain(self) -> tuple[str, ...]:
        result = tuple(self.errors)
        self.errors.clear()
        return result
