"""Verify visible public labels without returning any page values."""

import asyncio
import re
import sqlite3
from urllib.parse import urljoin

import msgspec
from playwright.async_api import ElementHandle, Error, Locator
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser._act import parse_selector
from dokimos.browser._env import PageEnv
from dokimos.browser._errors import Refused, Unavailable, UnsafeSession, WaitTimeout
from dokimos.browser._handles import FIELDS, INTERACTIVE, disposed
from dokimos.core.models import MacroStep, opt_str
from dokimos.core.report import AttemptRequest, Batch, Live, Marker

_SELECT = r"""(el, wanted) => {
    const live = () => el.matches('select') ? el : el.closest('label')?.control;
    const select = live(), interactive = INTERACTIVE;
    const clean = text => text.replace(/[\u200b\u00ad]/g, '').trim().replace(/\s+/g, ' ');
    const label = clean(wanted);
    return () => {
        if (!select?.matches('select')) return 'custom';
        if (!el.isConnected || select !== live() || select.options.length > 10000) return 'unavailable';
        if (!interactive(select) || select.matches(':disabled') || select.closest('[aria-disabled=true i]') ||
            !select.checkVisibility({visibilityProperty:true}) || !select.offsetWidth || !select.offsetHeight)
            return 'waiting';
        const matches = [...select.options].filter(
            option => option.value === wanted || clean(option.label) === label);
        if (matches.length > 1) return 'ambiguous';
        const option = matches[0];
        if (!option) return 'missing';
        if (option.matches(':disabled')) return 'waiting';
        const chosen = option.label;
        select.selectedIndex = option.index;
        select.dispatchEvent(new Event('input', {bubbles:true, composed:true}));
        select.dispatchEvent(new Event('change', {bubbles:true}));
        return [chosen];
    };
}""".replace("INTERACTIVE", INTERACTIVE)
_REFUSALS = {
    "ambiguous": "This choice matches multiple options. Take a snapshot and use a unique label or value.",
    "custom": "Not a native select. Click it to open it, take a snapshot, then click the option's ref.",
    "missing": "This select has no such option. Take a snapshot and use a listed option.",
    "unavailable": "Cannot verify the selection. Check the field and available choices again.",
}


async def select(target: Locator | ElementHandle, value: str, wait_seconds: float) -> str:
    """Resolve the choice and dispatch in one turn, after the live field becomes ready."""
    async with disposed(await target.evaluate_handle(_SELECT, value)) as choose:
        now = asyncio.get_running_loop().time
        end, reason = now() + wait_seconds, "unavailable"
        while now() < end:
            result = await choose.evaluate("select => select()")
            if not isinstance(result, str):
                return str(result[0])
            if result not in ("missing", "waiting"):
                raise Refused(_REFUSALS[result])
            reason = "missing" if result == "missing" else "unavailable"
            await asyncio.sleep(0.05)
        raise Refused(_REFUSALS[reason])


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


async def verify_session(env: PageEnv, live: Live) -> None:
    try:
        app = env.cfg.app.base_url.rstrip("/") + "/"
        if env.load_cfg() == env.cfg and (env.page.url + "/").startswith(app):
            extra = (live.role, live.release) if live.release else ()
            if await _match(env.page.locator("body"), live.account, live.agency, *extra):
                return
    except (Error, OSError, ValueError):
        pass
    raise UnsafeSession("Stop. Account, staging Agency or configuration unverified.")


async def arrival(env: PageEnv, batch: Batch, live: Live, op: str) -> None:
    from dokimos.store.codemap_store import verify_route

    visit = batch.visit
    if not visit or not visit.generation:
        raise ValueError
    try:
        verify_route(env.conn, visit, batch.environment)
        if op == "goto":
            return
        page = env.page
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
    env: PageEnv, request: AttemptRequest, step: MacroStep, route: str | None, *, result: bool = False
) -> None:
    batch, live = request.batch, request.live
    try:
        if not batch or not live:
            raise ValueError
        parse_selector(step.target or "", True)
        body = env.page.locator("body")
        component = await env.live_root(batch.snapshot_id, batch.frame)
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
            row = env.view.resolve_ref(batch.row, None)
            if not row or row[1] not in ("row", "listitem"):
                raise ValueError
            if not await _match(row[0], *live.row(result=result), record=True):
                raise ValueError
            if live.prepare and not result:
                await _needed(component, live, request, step)
        shared = bool(live.prepare and live.prepare.shared)
        if step.op == "click" and not await env.locators.ready_to_click(step, shared=shared):
            raise ValueError
    except (Error, ValueError):
        raise Unavailable("Live Prerequisite missing, ambiguous or stale. Recheck this case.") from None


async def wait_sample(env: PageEnv, live: Live, batch: Batch) -> None:
    root = await env.live_root(batch.snapshot_id, batch.frame)
    selector, number = live.flags[-1]
    target = root.locator(selector).filter(has_text=re.compile(rf"^\s*{number}\s*$"))
    try:
        await target.wait_for(state="visible", timeout=1500)
    except BrowserTimeout as exc:
        raise WaitTimeout("Independent sample timed out.") from exc


async def confirm(env: PageEnv, request: AttemptRequest, step: MacroStep, route: str | None) -> None:
    live = request.live
    if not live or not live.prepare:
        await verify(env, request, step, route)
        return
    if not live.state:
        raise ValueError
    await verify(env, request, msgspec.structs.replace(step, op="check"), route, result=True)
