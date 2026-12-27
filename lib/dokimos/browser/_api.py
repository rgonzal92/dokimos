"""Attribute one completed request to a trusted click in the current document."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import CDPSession, Error, Page, Request, Response

from dokimos.browser._handles import disposed
from dokimos.browser.snapshot import Snapshot
from dokimos.core.api import ApiCheck, ApiResult
from dokimos.core.config import App
from dokimos.core.endpoints import normalize_route, page_route
from dokimos.core.report import AttemptOutcome, AttemptRequest

_LISTEN = """(() => {
    let start, end, click, count = 0;
    function before(e) {
        if (e.isTrusted) {
            count++;
            click = e;
            start = performance.now();
        }
    }
    function after(e) {
        if (click === e) end = performance.now();
    }
    addEventListener('click', before, true);
    addEventListener('click', after);
    globalThis.finish = path => {
        removeEventListener('click', before, true);
        removeEventListener('click', after);
        delete globalThis.finish;
        clearTimeout(expire);
        if (!path || count !== 1 || end === undefined) return false;
        const matches = performance.getEntriesByName(location.origin + path, 'resource')
            .filter(e => ['fetch', 'xmlhttprequest'].includes(e.initiatorType)
                && start <= e.startTime && e.startTime <= end);
        return matches.length === 1 && matches[0].workerStart === 0;
    };
    const expire = setTimeout(finish, 30000);
})()"""


def _path(app: App, url: str, check: ApiCheck) -> str:
    if not app.allowed(url, base_only=True) or app.sign_in_url(url):
        return ""
    path = check.path
    if ":id" in path:
        source = urlsplit(url).path
        pattern = normalize_route(source)
        if pattern.count(":id") != 1:
            return ""
        before, after = pattern.split(":id")
        record = source.removeprefix(before).removesuffix(after)
        if not record or "/" in record or pattern.replace(":id", record) != source:
            return ""
        path = path.replace(":id", record)
    if path in app.graphql_paths or "graphql" in path.lower():
        return ""
    return path


async def admit(view: Snapshot, app: App, request: AttemptRequest, route: str | None) -> None:
    if not request.batch or not request.api or not _path(app, view.page.url, request.api):
        raise ValueError("Use a supported API path on the application origin.")
    if not route or page_route(route) not in {page_route(page) for page in request.pages}:
        raise ValueError("Verify the API check on a Page from this case.")
    await view.live_root(request.batch.snapshot_id, "")
    target = view.page.get_by_ref((request.cmd.steps[0].target or "").split(":")[-1])
    async with disposed(await target.element_handle(timeout=500)) as handle:
        if await handle.owner_frame() != view.page.main_frame:
            raise ValueError("Verify API status with a click in the main frame.")


class _Traffic:
    def __init__(self, page: Page, app: App, check: ApiCheck):
        self.page, self.app, self.check = page, app, check
        self.url = page.url
        self.path = _path(app, page.url, check)
        self.first: Request | None = None
        self.status = 0
        self.finished = self.duplicate = False

    def start(self, req: Request) -> None:
        if req.resource_type not in ("fetch", "xhr"):
            return
        if self.app.allowed(req.url, base_only=True) and urlsplit(req.url).path == self.path:
            if self.first:
                self.duplicate = True
            self.first = req

    def response(self, res: Response) -> None:
        if res.request is self.first and not res.from_service_worker:
            self.status = res.status

    def end(self, req: Request) -> None:
        if req is self.first:
            self.finished = True

    def result(self, attributed: bool) -> ApiResult:
        req = self.first
        if self.duplicate:
            return ApiResult(gap="ambiguous")
        if not req or req.method != self.check.method or not self.finished or not 200 <= self.status <= 599:
            return ApiResult(gap="incomplete")
        if req.redirected_from or req.redirected_to or 300 <= self.status < 400:
            return ApiResult(gap="redirect")
        if (
            not attributed
            or self.page.url != self.url
            or req.frame != self.page.main_frame
            or urlsplit(req.url).query
        ):
            return ApiResult(gap="unattributed")
        return ApiResult(self.status)


async def _listen(session: CDPSession) -> int:
    tree = await session.send("Page.getFrameTree")
    world = await session.send("Page.createIsolatedWorld", {"frameId": tree["frameTree"]["frame"]["id"]})
    context = int(world["executionContextId"])
    await session.send("Runtime.evaluate", dict(expression=_LISTEN, contextId=context))
    return context


async def observe(
    page: Page,
    app: App,
    request: AttemptRequest,
    action: Callable[[AttemptRequest], Awaitable[AttemptOutcome]],
) -> AttemptOutcome:
    if not request.api:
        return await action(request)
    traffic = _Traffic(page, app, request.api)
    result = ApiResult(gap="unavailable")
    cancelled = False
    session = None
    context = 0
    try:
        if traffic.path:
            with suppress(Error, TimeoutError):
                async with asyncio.timeout(2):
                    session = await page.context.new_cdp_session(page)
                    context = await _listen(session)
        page.on("request", traffic.start)
        page.on("response", traffic.response)
        page.on("requestfinished", traffic.end)
        outcome = await action(request)
    finally:
        page.remove_listener("request", traffic.start)
        page.remove_listener("response", traffic.response)
        page.remove_listener("requestfinished", traffic.end)
        if session:
            try:
                result = await _finish(session, context, traffic)
            except asyncio.CancelledError:
                cancelled = True
    return msgspec.structs.replace(outcome, api=result, cancelled=cancelled)


async def _finish(session: CDPSession, context: int, traffic: _Traffic) -> ApiResult:
    try:
        if context:
            with suppress(Error, TimeoutError):
                query = dict(expression=f"finish({json.dumps(traffic.path)})", contextId=context)
                async with asyncio.timeout(2):
                    answer = await session.send("Runtime.evaluate", query)
                return traffic.result(answer["result"].get("value") is True)
        return ApiResult(gap="unavailable")
    finally:
        with suppress(Error, TimeoutError):
            async with asyncio.timeout(2):
                await session.detach()
