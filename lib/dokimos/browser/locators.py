"""Resolve, approve and persist a live reference, explicit selector or Intent Locator."""

import re
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from functools import reduce
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import ElementHandle, Error, FrameLocator, Page
from playwright.async_api import Locator as Element

from dokimos.browser._refs import absence
from dokimos.browser.snapshot import Snapshot
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.files import read_allowlist
from dokimos.core.models import Locator, MacroStep, opt_str
from dokimos.core.sanitize import NUMBER, fence, intent_name, mask, private
from dokimos.store import db
from dokimos.store import navigation as nav


def _selector(root: Page | FrameLocator, selector: str) -> Element:
    if selector.startswith("label:"):
        return root.get_by_label(selector[6:], exact=True)
    if selector.startswith("text:"):
        return root.get_by_text(selector[5:], exact=True)
    return root.locator(selector)


def require_approval(identity: tuple[object, ...], description: str) -> None:
    key = sha256(msgspec.json.encode((str(Path.cwd()), identity))).hexdigest()
    try:
        grants = read_allowlist("counted.allow", create_dir=True)
    except FileNotFoundError:
        grants = set()
    except (PermissionError, OSError) as exc:
        raise ValueError("Use an owner-only regular counted.allow file (chmod 0600).") from exc
    if key not in grants:
        raise ValueError(f"Personal approval required for {description}: {key}")


class Control(msgspec.Struct, frozen=True):
    element: Element
    anchor: Locator | None = None
    cached: Locator | None = None
    frame: tuple[int, str] | None = None

    def commit(self, conn: sqlite3.Connection) -> tuple[str | None, str | None]:
        """Persist hit, heal or new anchor after a control action; return (outcome, intent)."""
        if not (self.anchor or self.cached or self.frame):
            return None, None
        try:
            with db.write(conn, busy_ms=100):
                if self.cached:
                    page_id, intent = self.cached.page_id, self.cached.intent
                    # A different connection may have changed the identity during the browser action.
                    if nav.get_locator(conn, page_id, intent) != self.cached or not nav.record_hit(
                        conn, page_id, intent
                    ):
                        return "unknown", intent
                if self.frame:
                    nav.learn_frame(conn, *self.frame)
                if self.anchor and self.cached and self.anchor != self.cached:
                    regressed = bool(self.cached.aria_name and not self.anchor.aria_name)
                    nav.record_heal(conn, self.anchor, a11y_regressed=regressed)
                    return "healed", self.anchor.intent
                if self.anchor and not self.cached:
                    nav.upsert_locator(conn, self.anchor)
                    return "stored", self.anchor.intent
        except sqlite3.Error as exc:
            if not db.busy(exc):
                raise
            return None, None
        return ("reused", self.cached.intent) if self.cached else (None, None)


@asynccontextmanager
async def _disposed(handle: ElementHandle) -> AsyncIterator[ElementHandle]:
    try:
        yield handle
    finally:
        with suppress(Error):
            await handle.dispose()


def _role(root: Page | FrameLocator | Element, role: Any, name: str | None = None) -> Element:
    return root.get_by_role(role, name=name, exact=True)


def _frame(page: Page, chain: str) -> Page | FrameLocator:
    root: Page | FrameLocator = page
    for selector in chain.split(" >> ") if chain else ():
        root = root.frame_locator(selector)
    return root


async def _owner_chain(element: Element) -> str | None:
    async with _disposed(await element.element_handle()) as handle:
        frame = await handle.owner_frame()
        selectors = []
        while frame and frame.parent_frame:
            async with _disposed(await frame.frame_element()) as owner:
                css = await owner.evaluate("""el => {
                    if (el.id) return '#' + CSS.escape(el.id);
                    for (const key of ['data-testid','name','title']) {
                        const value = el.getAttribute(key);
                        if (value) return 'iframe[' + key + '=' + CSS.escape(value) + ']';
                    }
                    return 'iframe';
                }""")
                if await frame.parent_frame.locator(css).count() != 1:
                    return None
            selectors.append(css)
            frame = frame.parent_frame
        return " >> ".join(reversed(selectors))


_FIELDS = "input,textarea,select,option,[contenteditable],[role=textbox],[role=spinbutton]"
_SAFE_CSS = re.compile(
    r"""(?:[.\w#* ,+~-]|>(?!>)|\[(?:data-[\w-]+|id|name|class|type|role|aria-label)(?:=[\w."'-]+)?\])+"""
)


async def _explicit(root: Page | FrameLocator | Element, target: str, step: MacroStep) -> Element:
    if step.op != "check":
        return _target(root, target)
    if target.startswith("css:") and not _SAFE_CSS.fullmatch(target[4:]):
        raise ValueError("Use a simple CSS selector for a UI check.")
    element = _target(root, target)
    if not target.startswith(("text:", "role:")):
        return element
    if mask(target) != target:
        raise ValueError("Use a non-sensitive selector for a UI check.")
    fields = f":is({_FIELDS})"
    safe = f":not({fields}):not(:has({fields}))"
    role = target.startswith("role:")
    if role:
        safe += ",:is(input:not([type=submit],[type=button],[type=reset]),textarea,select,[aria-label])"
    safe = f":is({safe}):not({fields} *)"
    if absence(step):
        if role:
            excluded = _role(root, target.split(":")[1]).and_(root.locator(f":not({safe})"))
        else:
            excluded = root.locator(
                "textarea,select,[contenteditable],[role=textbox],[role=spinbutton],"
                "input:is([type=submit],[type=button],[type=reset])"
            )
        if await excluded.count():
            raise ValueError("Use a test ID or simple CSS to check absence around private fields.")
    return element.and_(root.locator(safe))


def _target(root: Page | FrameLocator | Element, target: str) -> Element:
    prefix, _, value = target.partition(":")
    if value:
        if prefix == "testid":
            return root.get_by_test_id(value)
        if prefix == "text":
            return root.get_by_text(value, exact=True)
        if prefix == "css":
            return root.locator(value)
        role, _, name = value.partition(":")
        if role.isalpha() and name.strip():
            return _role(root, role, name)
    raise ValueError("Invalid selector. Use role:button:Details, text:Details, testid:search or css:#search.")


async def _resolve(
    view: Snapshot, conn: sqlite3.Connection, step: MacroStep, page_id: int
) -> tuple[Element, Locator | None, bool | None, tuple[str, str] | None, str | None]:
    target, scope = step.target or "", opt_str(step.scope)
    checking = step.op == "check"
    if resolved := view.resolve_ref(target, scope):
        element, role, name = resolved
        if not checking and await element.count() != 1:
            raise ValueError("Stale reference (element unavailable). Take a new snapshot.")
        chain = "" if checking or view.main_ref(target) else await _owner_chain(element)
        return element, None, False, (role, name), chain
    root = view.root(scope, allow_iframe_owner=False)
    if checking and isinstance(root, Element) and await root.count() != 1:
        raise ValueError("UI check scope unavailable. Take a new snapshot.")
    if target.startswith(("role:", "text:", "css:", "testid:")):
        element = await _explicit(root, target, step)
        info = None
        if target.startswith("role:") and opt_str(step.save_as):
            _, role, name = target.split(":", 2)
            info = (role, name)
        chain = await _owner_chain(element) if scope and not checking else ""
        if not scope and (stored := nav.page_frame(conn, page_id)):
            framed = await _explicit(_frame(view.page, stored), target, step)
            if not await element.count():
                element, chain = framed, stored
            elif await framed.count():
                raise ValueError("Ambiguous control in page and frame. Use a Snapshot Ref or scope.")
        return element, None, False, info, chain
    cached = None if ":" in target or scope or not page_id else nav.get_locator(conn, page_id, target)
    if not cached:
        raise ValueError("Unknown intent. Take a snapshot or use an explicit selector.")

    element, missing = await _cached(_frame(view.page, cached.frame_chain), cached, step)
    return element, cached, missing, None, cached.frame_chain


async def _cached(
    frame: Page | FrameLocator, cached: Locator, step: MacroStep
) -> tuple[Element, bool | None]:
    candidates, named = await _candidates(frame, cached, step)
    exact = reduce(Element.and_, candidates)
    counting = step.op == "check" and (opt_str(step.value) or "").startswith("count=")
    immediate = counting or step.op == "check" and step.value == "hidden"
    matches = await exact.count()
    if matches == 1 or counting and matches:
        return exact, None
    if not immediate:
        attached = reduce(Element.or_, candidates)
        if step.op == "wait":
            attached = attached.filter(visible=True)
        await attached.first.wait_for(state="attached")
    surviving = [item for item in candidates if await item.count()]
    if immediate and not surviving:
        return exact, None
    if not surviving:
        raise ValueError("Intent Locator unavailable. Take a new snapshot.")
    missing = None if len(surviving) == len(candidates) else named is not None and named not in surviving
    if missing and step.op == "check":
        raise ValueError("Cannot verify saved accessible name.")
    if missing:
        surviving.append(_role(frame, cached.aria_role))
    if missing and cached.aria_role == "button" and NUMBER.match(cached.aria_name or ""):
        suffix = re.escape(NUMBER.sub("", cached.aria_name or ""))
        surviving.append(frame.get_by_role("button", name=re.compile(NUMBER.pattern + suffix + "$")))
    element = reduce(Element.and_, surviving)
    if await element.count() != 1:
        raise ValueError("Ambiguous control. Take a new snapshot.")
    return element, missing


async def _candidates(
    frame: Page | FrameLocator, cached: Locator, step: MacroStep
) -> tuple[list[Element], Element | None]:
    candidates = []
    named = None
    if cached.test_id:
        candidates.append(frame.get_by_test_id(cached.test_id))
    if cached.aria_role and cached.aria_name:
        named = await _explicit(frame, f"role:{cached.aria_role}:{cached.aria_name}", step)
        candidates.append(named)
    if cached.stable_selector:
        selector = cached.stable_selector
        if selector.startswith("text:"):
            candidates.append(await _explicit(frame, selector, step))
        else:
            candidates.append(_selector(frame, selector))
    if not candidates:
        raise ValueError("Missing saved identity.")
    return candidates, named


async def _approved_button(
    page: Page, route: str | None, element: Element, anchor: Locator, name: str
) -> Element:
    test_id, selector = anchor.test_id, anchor.stable_selector
    frame_root = _frame(page, anchor.frame_chain)
    exact = _role(frame_root, "button", name)
    if test_id:
        exact = exact.and_(frame_root.get_by_test_id(test_id))
    if selector:
        exact = exact.and_(_selector(frame_root, selector))
    async with _disposed(await element.element_handle()) as node:
        if await exact.count() != 1 or not await exact.evaluate("(el,ref)=>el===ref", node):
            raise ValueError("Ambiguous control.")
    origin = urlsplit(page.url)[:2]
    stable = msgspec.structs.replace(anchor, page_id=0, aria_name=NUMBER.sub("", name))
    require_approval((origin, route, stable), fence(f"{route} / {anchor.intent} ({name})"))
    return exact


async def _numbered(view: Snapshot, step: MacroStep, chain: str, element: Element) -> int:
    """Ref and scope locators start at the main page even when their element is framed."""
    via_snapshot = opt_str(step.scope) or view.resolve_ref(step.target or "", None)
    root = view.page if via_snapshot else _frame(view.page, chain)
    buttons = root.get_by_role("button", name=NUMBER)
    return await element.and_(buttons.or_(buttons.locator("*"))).count()


async def control(
    view: Snapshot,
    conn: sqlite3.Connection,
    step: MacroStep,
    route: str | None,
    page_id: int,
    *,
    load_cfg: Callable[[], WorkspaceConfig] = load_config,
) -> Control:
    element, cached, missing, ref_info, chain = await _resolve(view, conn, step, page_id)

    save_as = opt_str(step.save_as)

    def finish(el: Element, saved: Locator | None) -> Control:
        if save_as and not saved:
            raise ValueError("No stable anchor for this control.")
        safe = page_id and chain and len(chain) <= 300 and mask(chain) == chain and not private(chain)
        return Control(el, saved, cached, (page_id, chain) if safe and chain else None)

    learning = ref_info is not None and step.op in {"click", "fill", "select"}
    if chain is None or not page_id or not (cached or save_as or learning):
        return finish(element, None)
    try:
        candidates = load_cfg().counted_controls
    except (OSError, ValueError) as exc:
        raise ValueError("Check counted controls in local settings.") from exc
    configured = any(
        c.route == route and c.intent == (cached.intent if cached else save_as) for c in candidates
    )
    # A unique exact role-and-name match already proves an ordinary non-numbered label.
    can_reuse = missing is None and not configured
    if cached and can_reuse and cached.aria_role and cached.aria_name:
        if not NUMBER.match(cached.aria_name.strip()):
            return finish(element, cached)
    numbered = 0
    if not ref_info or ref_info[0] == "button":
        numbered = await _numbered(view, step, chain, element)
    if cached and can_reuse and (cached.test_id or cached.stable_selector) and not numbered:
        return finish(element, cached)
    test_id, dom_id = await element.evaluate("el => [el.getAttribute('data-testid'), el.id]")
    selector = "#" + dom_id if re.fullmatch(r"[a-zA-Z_][\w-]*", dom_id) else None
    if cached:
        intent = cached.intent
        role, name = cached.aria_role, cached.aria_name
    else:
        role, name = ref_info or ("", "")
        label = f"{role}_{name}" if name else test_id or ""
        intent = save_as or intent_name(label)
    counted = configured or numbered or (role == "button" and NUMBER.match(name or ""))
    if counted and not (cached or save_as):
        return finish(element, None)
    if counted or missing:
        label = await element.evaluate("""el=>el.getAttribute('aria-label') ||
            el.getAttribute('aria-labelledby')?.split(/ +/).map(id=>el.ownerDocument.getElementById(id)
                ?.textContent).join(' ') || el.innerText || ''""")
        live = " ".join(label.split())
        if counted:
            eligible = configured and (cached or save_as) and (test_id or selector)
            if not eligible or step.op != "click" or not numbered:
                raise ValueError("Counted reuse requires a configured button and stable ID.")
            if not NUMBER.match(live) or (name and NUMBER.sub("", name) != NUMBER.sub("", live)):
                raise ValueError("Cannot verify button name.")
            role, name = "button", live
        elif live:
            raise ValueError("Cannot verify button name.")
        else:
            role = name = None
    if not intent or not (test_id or selector or (role and name)):
        return finish(element, None)
    if any(mask(s) != s or len(s) > 300 for s in (intent, chain, test_id, selector, name) if s):
        raise ValueError("Unsafe control identity.")
    anchor = Locator(page_id, intent, chain, test_id, role or None, name or None, selector)
    if counted and name:
        element = await _approved_button(view.page, route, element, anchor, name)
    return finish(element, anchor)


async def _matches(element: Element, value: str) -> bool:
    if value in ("visible", "hidden"):
        return await element.is_visible() == (value == "visible")
    if value in ("disabled", "enabled"):
        return await element.is_enabled() == (value == "enabled")
    if value == "editable":
        return await element.is_editable()
    if value == "readonly":
        return bool(
            await element.evaluate(
                "el => el.readOnly === true || el.getAttribute('aria-readonly') === 'true'"
            )
        )
    if value in ("checked", "unchecked"):
        return await element.is_checked() == (value == "checked")
    if value in ("pressed", "expanded"):
        return await element.get_attribute("aria-" + value) == "true"
    if re.fullmatch(r"count=[0-9]{1,9}", value):
        return await element.count() == int(value[6:])
    if value.startswith("text="):
        expected = value[5:].strip()
        if not 1 <= len(expected) <= 300 or mask(expected) != expected:
            raise ValueError("Use short, non-sensitive text for a UI check.")
        return await element.is_visible() and bool(
            await element.evaluate(
                r"""(el, [fields, expected]) => {
                    if (el.closest(fields) || el.querySelector(fields)) throw new Error();
                    return el.innerText?.trim().replace(/\s+/g, ' ') === expected;
                }""",
                [_FIELDS, expected],
            )
        )
    raise ValueError("Invalid UI check.")


class CheckFailed(ValueError):
    pass


async def check(view: Snapshot, conn: sqlite3.Connection, step: MacroStep, page_id: int) -> None:
    value = opt_str(step.value) or ""
    if opt_str(step.save_as) is not None:
        raise ValueError("Omit save_as for a UI check.")
    try:
        element, *_ = await _resolve(view, conn, step, page_id)
        if value in ("valid", "invalid", "retained"):
            if await view.check_fill(element, value):
                return
        elif await _matches(element, value):
            return
    except Error:
        raise ValueError("UI check unavailable. Verify target and readiness.") from None
    raise CheckFailed(f"UI check failed ({value.partition('=')[0]}).")
