"""Verify visible public labels without returning any page values."""

from collections.abc import Callable

from playwright.async_api import Error, Locator

from dokimos.browser._act import parse_selector
from dokimos.browser._checkpoint import FIELDS
from dokimos.browser.locators import ready_to_click
from dokimos.browser.snapshot import Snapshot
from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import MacroStep, opt_str
from dokimos.core.run_events import Batch, Live, Marker


class UnsafeSession(ValueError):
    pass


class Unavailable(ValueError):
    pass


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
            if await _match(view.page.locator("body"), live.account, live.agency):
                return
    except (Error, OSError, ValueError):
        pass
    raise UnsafeSession("Stop. Account, staging Agency or configuration unverified.")


async def verify(view: Snapshot, live: Live, batch: Batch, step: MacroStep, route: str | None) -> None:
    try:
        parse_selector(step.target or "", True)
        body = view.page.locator("body")
        component = await view.live_root(batch.snapshot_id, batch.frame)
        if live.route != route or (
            batch.frame and await component.evaluate("() => location.origin") != live.frame_origin
        ):
            raise ValueError
        if opt_str(step.scope) != (batch.row or batch.frame or None) or opt_str(step.save_as):
            raise ValueError
        if not await _match(body, live.role) or not await _match(component, *live.component()):
            raise ValueError
        if live.identity and live.state:
            row = view.resolve_ref(batch.row, None)
            if not row or row[1] not in ("row", "listitem"):
                raise ValueError
            if not await _match(row[0], live.identity, live.state, record=True):
                raise ValueError
        if step.op == "click" and not await ready_to_click(view, step):
            raise ValueError
    except (Error, ValueError):
        raise Unavailable("Live Prerequisite missing, ambiguous or stale. Recheck this case.") from None
