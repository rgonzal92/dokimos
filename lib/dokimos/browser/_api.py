"""Attribute one completed request to a trusted click in the current document."""

import json
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import CDPSession, Page, Request, Response

from dokimos.browser import _observer
from dokimos.browser._env import PageEnv
from dokimos.core.api import ApiCheck, ApiResult
from dokimos.core.config import App
from dokimos.core.endpoints import normalize_route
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


def admit(env: PageEnv, request: AttemptRequest, check: ApiCheck) -> None:
    if not _path(env.cfg.app, env.page.url, check):
        raise ValueError("Use a supported API path on the application origin.")
    _observer.admit(env, request, "Verify the API check", "Verify API status with a click")


class _Traffic:
    def __init__(self, page: Page, app: App, check: ApiCheck):
        self.page, self.app, self.check = page, app, check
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

    def result(self, attributed: bool, moved: bool) -> ApiResult:
        req = self.first
        if self.duplicate:
            return ApiResult(gap="ambiguous")
        if not req or req.method != self.check.method or not self.finished or not 200 <= self.status <= 599:
            return ApiResult(gap="incomplete")
        if req.redirected_from or req.redirected_to or 300 <= self.status < 400:
            return ApiResult(gap="redirect")
        if not attributed or moved or req.frame != self.page.main_frame or urlsplit(req.url).query:
            return ApiResult(gap="unattributed")
        return ApiResult(self.status)


async def observe(
    env: PageEnv, request: AttemptRequest, check: ApiCheck, action: _observer.Action
) -> AttemptOutcome:
    page = env.page
    observer, traffic = _observer.Observer(env, request), _Traffic(page, env.cfg.app, check)

    async def prepare(cdp: CDPSession) -> _observer.Read[ApiResult]:
        if not traffic.path:
            raise ValueError("Unsupported API path.")
        _, context = await _observer.world(cdp)
        await _observer.evaluate(cdp, context, _LISTEN)

        async def read(_: AttemptOutcome | None) -> ApiResult:
            clicked = await _observer.evaluate(cdp, context, f"finish({json.dumps(traffic.path)})")
            return traffic.result(clicked.get("value") is True, observer.moved)

        return read

    async def watched(admitted: AttemptRequest) -> AttemptOutcome:
        page.on("request", traffic.start)
        page.on("response", traffic.response)
        page.on("requestfinished", traffic.end)
        try:
            return await action(admitted)
        finally:
            page.remove_listener("request", traffic.start)
            page.remove_listener("response", traffic.response)
            page.remove_listener("requestfinished", traffic.end)

    outcome, result = await observer.run(watched, prepare, lambda _: ApiResult(gap="unavailable"), 2)
    return msgspec.structs.replace(outcome, api=result)
