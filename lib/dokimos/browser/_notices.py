"""Match console errors from opening a page against the user's personal approvals (ADR-0016)."""

import asyncio
import re
from collections.abc import Callable
from hashlib import sha256
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import ConsoleMessage, Error, Frame, Page, Request

from dokimos.browser._diagnostics import Detail
from dokimos.core.config import App
from dokimos.core.files import read_allowlist

_READS = ("wait", "check")
_LONGEST = 65_536
_MOST = 100
_FINISH_SECONDS = 2.0
_SURROGATE = re.compile("[\ud800-\udfff]")
_EXACT = """(first, rest) => {
    let shape = '';
    for (let i = 0; i <= rest.length; i++) {
        const value = i === 0 ? first : rest[i - 1];
        if (value === null) shape += 'null;';
        else if (typeof value === 'string') shape += 's' + value.length + ';';
        else if (typeof value === 'number') shape += value === 0 && 1 / value < 0 ? '-0;' : 'n;';
        else if (typeof value === 'boolean') shape += 'b;';
        else return null;
    }
    return [location.origin, shape];
}"""


def _digest(page_url: str, script_url: str, text: str) -> str:
    """Hash the page origin, script path without query, and unredacted message as separate values."""
    page, script = urlsplit(page_url), urlsplit(script_url)
    origin = f"{page.scheme}://{page.netloc}"
    source = f"{script.scheme}://{script.netloc}{script.path}"
    return sha256(msgspec.json.encode(("startup notice", origin, source, text))).hexdigest()


class StartupNotices:
    """Watch one page. A batch qualifies from the document its first `goto` loads until a step can act.

    The caller counts each error as blocking first. Only a finished match calls `approve`.
    """

    def __init__(self, page: Page, app: App, approve: Callable[[Detail], None]) -> None:
        self._page, self._app, self._approve = page, app, approve
        self.listeners = [("request", self._requested), ("framenavigated", self._navigated)]
        self._checks: dict[asyncio.Task[None], Detail] = {}
        self._grants: set[str] | None = None
        self._seen, self._load = 0, ""

    def step(self, op: str) -> None:
        if self._load == "over":
            return
        if op == "goto":
            self._load = "asked"
        elif not self._load or op not in _READS:
            self._load = "over"

    def _requested(self, request: Request) -> None:
        if self._load in ("asked", "loaded") and request.is_navigation_request():
            try:
                if request.frame == self._page.main_frame:
                    self._load = "sent" if self._load == "asked" else "over"
            except Error:
                return

    def _navigated(self, frame: Frame) -> None:
        if self._load in ("sent", "loaded") and frame == self._page.main_frame:
            self._load = "loaded" if self._load == "sent" else "over"

    def identify(self, message: ConsoleMessage) -> str:
        """Return the digest a user could approve, or nothing when this error must block."""
        url, text = str(message.location.get("url", "")), message.text
        if self._load != "loaded" or self._seen >= _MOST or not text or len(text) > _LONGEST:
            return ""
        if len(url) > _LONGEST or not url.isascii() or _SURROGATE.search(text) or self._app.sign_in_url(url):
            return ""
        if not self._app.allowed(url) or not self._app.allowed(self._page.url):
            return ""
        self._seen += 1
        return _digest(self._page.url, url, text)

    def check(self, message: ConsoleMessage, row: Detail) -> None:
        self._checks[asyncio.create_task(self._check(message, row))] = row

    async def _check(self, message: ConsoleMessage, row: Detail) -> None:
        source = await self._exact(message)
        if source is None:
            row.pop("grant", None)
            return
        row["grant"] = sha256(msgspec.json.encode((row["grant"], source))).hexdigest()
        if row["grant"] in self._approved():
            self._approve(row)

    async def _exact(self, message: ConsoleMessage) -> tuple[str, str] | None:
        """Bind the displayed text to exact primitive argument boundaries and the logging frame."""
        args = message.args
        if not 0 < len(args) <= _MOST:
            return None
        try:
            match await args[0].evaluate(_EXACT, args[1:]):
                case [str(origin), str(shape)] if self._app.allowed(origin) and not self._app.sign_in_url(
                    origin
                ):
                    return origin, shape
        except (Error, TypeError, ValueError):
            return None
        return None

    def _approved(self) -> set[str]:
        """Read the grants once per batch. A missing or unsafe file approves nothing."""
        if self._grants is None:
            try:
                self._grants = read_allowlist("console.allow")
            except (OSError, ValueError):
                self._grants = set()
        return self._grants

    async def finish(self) -> None:
        """Give each error of this batch a bounded time to match."""
        if self._checks:
            await asyncio.wait(self._checks, timeout=_FINISH_SECONDS)

    def drain(self) -> None:
        """End the batch. An error that did not finish its check stays blocking without a digest."""
        for task, row in self._checks.items():
            if not task.done():
                task.cancel()
                row.pop("grant", None)
        self._checks.clear()
        self._grants, self._seen, self._load = None, 0, ""
