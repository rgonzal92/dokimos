"""Verify visible public labels without returning any page values."""

import re
import sqlite3
from collections.abc import Callable
from urllib.parse import urljoin

import msgspec
from playwright.async_api import ElementHandle, Error, Locator
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser._act import parse_selector
from dokimos.browser._checkpoint import FIELDS
from dokimos.browser.locators import ready_to_click
from dokimos.browser.snapshot import Snapshot
from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import MacroStep, opt_str
from dokimos.core.report import AttemptFailure, AttemptRequest, Batch, Live, Marker


class AttemptStop(ValueError):
    failure: AttemptFailure


class UnsafeSession(AttemptStop):
    failure = AttemptFailure.SAFETY


class Unavailable(AttemptStop):
    failure = AttemptFailure.PREREQUISITE


class WaitTimeout(AttemptStop):
    failure = AttemptFailure.WAIT_TIMEOUT

    def __init__(self, reason: str, step: MacroStep | None = None) -> None:
        super().__init__(reason)
        self.step = step


class Cropped(AttemptStop):
    failure = AttemptFailure.CROPPED


class Refused(AttemptStop):
    """A step stopped before dispatch. As the first step it leaves the record unlocked."""

    failure = AttemptFailure.PREFLIGHT


_READY = r"""async (el, [wanted, limit]) => {
    const select = el.matches('select') ? el : el.closest('label')?.control;
    if (!select?.matches('select')) return {problem: 'custom'};
    const clean = text => text.replace(/[\u200b\u00ad]/g, '').trim().replace(/\s+/g, ' ');
    const found = () => [...select.options].find(
        option => [option.value, option.label].includes(wanted) || clean(option.label) === clean(wanted));
    for (const end = performance.now() + limit; !found();) {
        if (performance.now() > end) return {problem: 'missing'};
        await new Promise(done => setTimeout(done, 50));
    }
    return {label: found().label};
}"""
_REFUSALS = {
    "custom": "Not a native select. Click it to open it, take a snapshot, then click the option's ref.",
    "missing": "This select has no such option. Take a snapshot and use a listed option.",
}


async def select(target: Locator | ElementHandle, value: str, wait_seconds: float) -> str:
    """Return the chosen label. Match as Playwright does and give late options its usual wait."""
    found = await target.evaluate(_READY, [value, wait_seconds * 1000])
    if problem := found.get("problem"):
        raise Refused(_REFUSALS[problem])
    await target.select_option(value)
    return str(found["label"])


async def _match(root: Locator, *markers: Marker, record: bool = False) -> bool:
    return bool(
        await root.evaluate(
            r"""(root,[markers,fields,record]) => {
            const seen = new Set();
            return markers.every(([selector, expected], index) => {
                const matches = node => !node.closest(fields) && !node.querySelector(fields)
                    && node.checkVisibility({opacityProperty:true,visibilityProperty:true})
                    && node.offsetWidth && node.offsetHeight
                    && node.innerText?.trim().replace(/\s+/g,' ') === expected;
                const nodes = root.querySelectorAll(selector), node = nodes[0];
                if (nodes.length !== 1 || seen.has(node) || !matches(node)) return false;
                seen.add(node);
                return !record || index !== 0
                    || [...root.ownerDocument.querySelectorAll(selector)].filter(matches).length === 1;
            });
        }""",
            [markers, FIELDS, record],
            timeout=500,
        )
    )


async def verify_session(
    view: Snapshot, live: Live, cfg: WorkspaceConfig, load: Callable[[], WorkspaceConfig]
) -> None:
    try:
        app = cfg.app.base_url.rstrip("/") + "/"
        if load() == cfg and (view.page.url + "/").startswith(app):
            extra = (live.role, live.release) if live.release else ()
            if await _match(view.page.locator("body"), live.account, live.agency, *extra):
                return
    except (Error, OSError, ValueError):
        pass
    raise UnsafeSession("Stop. Account, staging Agency or configuration unverified.")


async def arrival(view: Snapshot, conn: sqlite3.Connection, batch: Batch, live: Live, op: str) -> None:
    from dokimos.store.codemap_store import verify_route

    visit = batch.visit
    if not visit or not visit.generation:
        raise ValueError
    try:
        verify_route(conn, visit, batch.environment)
        if op == "goto":
            return
        page = view.page
        if page.url != urljoin(batch.environment, live.route.replace(":id", str(visit.number))):
            raise ValueError
        if op == "wait":
            return
        root = page.locator("body")
        if visit.frame:
            root = page.frame_locator(visit.frame).locator("body")
            if await root.evaluate("() => location.origin", timeout=500) != live.frame_origin:
                raise ValueError
        if await _match(root, *live.component()):
            return
    except (Error, ValueError, sqlite3.Error):
        pass
    raise UnsafeSession("Record, route, frame or deployment unverified. Stop. Never replay.")


async def _needed(component: Locator, live: Live, request: AttemptRequest, step: MacroStep) -> None:
    change = live.prepare
    if not change or not live.state or step.target != "role:button:" + change.button:
        raise ValueError
    if (
        not change.shared
        and not change.restore
        and await component.evaluate(
            r"""(root, [selector, value, fields]) => [...root.querySelectorAll(selector)].some(
                el => !el.closest(fields) && !el.querySelector(fields)
                    && el.innerText?.trim().replace(/\s+/g, ' ') === value)""",
            [live.state[0], change.after, FIELDS],
            timeout=500,
        )
    ):
        raise ValueError
    request.verify_preparation()


async def verify(
    view: Snapshot, request: AttemptRequest, step: MacroStep, route: str | None, *, result: bool = False
) -> None:
    batch, live = request.batch, request.live
    try:
        if not batch or not live:
            raise ValueError
        parse_selector(step.target or "", True)
        body = view.page.locator("body")
        component = await view.live_root(batch.snapshot_id, batch.frame)
        if (
            live.route != route
            or (batch.frame and await component.evaluate("() => location.origin") != live.frame_origin)
            or opt_str(step.scope) != (batch.row or batch.frame or None)
            or opt_str(step.save_as)
        ):
            raise ValueError
        if not await _match(body, live.role) or not await _match(component, *live.component()):
            raise ValueError
        if live.identity and live.state:
            row = view.resolve_ref(batch.row, None)
            if not row or row[1] not in ("row", "listitem"):
                raise ValueError
            if not await _match(row[0], *live.row(result=result), record=True):
                raise ValueError
            if live.prepare and not result:
                await _needed(component, live, request, step)
        shared = bool(live.prepare and live.prepare.shared)
        if step.op == "click" and not await ready_to_click(view, step, shared=shared):
            raise ValueError
    except (Error, ValueError):
        raise Unavailable("Live Prerequisite missing, ambiguous or stale. Recheck this case.") from None


async def wait_sample(view: Snapshot, live: Live, batch: Batch) -> None:
    root = await view.live_root(batch.snapshot_id, batch.frame)
    selector, number = live.flags[-1]
    target = root.locator(selector).filter(has_text=re.compile(rf"^\s*{number}\s*$"))
    try:
        await target.wait_for(state="visible", timeout=1500)
    except BrowserTimeout as exc:
        raise WaitTimeout("Independent sample timed out.") from exc


async def confirm(view: Snapshot, request: AttemptRequest, step: MacroStep, route: str | None) -> None:
    live = request.live
    if not live or not live.prepare:
        await verify(view, request, step, route)
        return
    if not live.state:
        raise ValueError
    await verify(view, request, msgspec.structs.replace(step, op="check"), route, result=True)
