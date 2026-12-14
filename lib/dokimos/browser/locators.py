"""Resolve a live reference, explicit selector or remembered control."""

import re
from functools import reduce
from typing import Any
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import FrameLocator, Page
from playwright.async_api import Locator as Element

from dokimos.browser.auth import require_approval
from dokimos.browser.snapshot import Snapshot
from dokimos.core.config import load_config
from dokimos.core.models import Locator, MacroStep
from dokimos.core.sanitize import fence, mask

NUMBER = re.compile(r"^[0-9]+\s+")


def _role(root: Page | FrameLocator | Element, role: Any, name: str | None = None) -> Element:
    return root.get_by_role(role, name=name, exact=True)


def _frame(page: Page, chain: str) -> Page | FrameLocator:
    root: Page | FrameLocator = page
    if chain:
        for selector in chain.split(" >> "):
            root = root.frame_locator(selector)
    return root


async def resolve(view: Snapshot, step: MacroStep, cached: Locator | None) -> tuple[Element, bool | None]:
    target = step.target or ""
    if target in view.refs:
        if step.scope is not None:
            raise ValueError("Use the reference alone. It already includes its scope.")
        element = view.page.get_by_ref(target.split(":")[1])
        if await element.count() != 1:
            raise ValueError("Stale reference (element unavailable). Take a new snapshot.")
        return element, False
    if re.fullmatch(r"(?:s\d+:)?(?:f\d+(?:e\d+)?|e\d+)", target):
        if target in view.frames:
            raise ValueError("Put the frame in steps[i].scope and use an explicit selector.")
        raise view.invalid(target)
    if step.scope in view.refs and view.refs[step.scope][0] == "iframe":
        raise ValueError("Iframe owner. Use the separate frame scope beside iframe.")
    root = view.root(step.scope)
    prefix, _, value = target.partition(":")
    if value:
        if prefix == "testid":
            return root.get_by_test_id(value), False
        if prefix == "text":
            return root.get_by_text(value, exact=True), False
        if prefix == "css":
            return root.locator(value), False
        if prefix == "role":
            role, _, name = value.partition(":")
            if role.isalpha() and name.strip():
                return _role(root, role, name), False
    if prefix in ("role", "text", "css", "testid"):
        raise ValueError(
            "Invalid selector. Use role:button:Details, text:Details, testid:search or css:#search."
        )
    if not cached or step.scope:
        raise ValueError("Unknown intent. Take a snapshot or use an explicit selector.")

    frame = _frame(view.page, cached.frame_chain)
    candidates = []
    named = None
    if cached.test_id:
        candidates.append(frame.get_by_test_id(cached.test_id))
    if cached.aria_role and cached.aria_name:
        named = _role(frame, cached.aria_role, cached.aria_name)
        candidates.append(named)
    if cached.stable_selector:
        candidates.append(frame.locator(cached.stable_selector))
    if not candidates:
        raise ValueError("Missing saved identity.")
    exact = reduce(Element.and_, candidates)
    if await exact.count() == 1:
        return exact, None
    attached = reduce(Element.or_, candidates)
    if step.op == "wait":
        attached = attached.filter(visible=True)
    await attached.first.wait_for(state="attached", timeout=4000 if step.op == "wait" else 1000)
    surviving = [item for item in candidates if await item.count()]
    if not surviving:
        raise ValueError("Saved control unavailable. Take a new snapshot.")
    missing = named is not None and named not in surviving
    if missing:
        surviving.append(_role(frame, cached.aria_role))
    if missing and cached.aria_role == "button" and NUMBER.match(cached.aria_name or ""):
        suffix = re.escape(NUMBER.sub("", cached.aria_name or ""))
        surviving.append(frame.get_by_role("button", name=re.compile(NUMBER.pattern + suffix + "$")))
    element = reduce(Element.and_, surviving)
    if await element.count() != 1:
        raise ValueError("Ambiguous control. Take a new snapshot.")
    return element, missing


async def control(
    view: Snapshot,
    step: MacroStep,
    location: tuple[str, str | None, int],
    cached: Locator | None,
    saving: bool,
) -> tuple[Element, Locator | None]:
    _, route, page_id = location
    element, missing = await resolve(view, step, cached)
    ref = step.target in view.refs
    learning = ref and step.op in {"click", "fill", "select"}
    if not page_id or not (cached or saving or step.save_as or learning):
        return element, None
    try:
        candidates = load_config().counted_controls
    except (OSError, ValueError) as exc:
        raise ValueError("Check counted controls in local settings.") from exc
    configured = any(
        c.route == route and c.intent == (cached.intent if cached else step.save_as) for c in candidates
    )
    # A unique exact role-and-name match already proves an ordinary non-numbered label.
    if cached and missing is None and not configured and cached.aria_role and cached.aria_name:
        if not NUMBER.match(cached.aria_name.strip()):
            return element, cached
    test_id, dom_id = await element.evaluate("el => [el.getAttribute('data-testid'), el.id]")
    selector = "#" + dom_id if re.fullmatch(r"[a-zA-Z_][\w-]*", dom_id) else None
    if cached:
        intent, chain = cached.intent, cached.frame_chain
        role, name = cached.aria_role, cached.aria_name
    else:
        role, name = view.refs.get(step.target or "", ("", ""))
        label = f"{role}_{name}" if name else test_id or ""
        intent = step.save_as or re.sub(r"\W+", "_", label.lower()).strip("_")
        handle = await element.element_handle()
        frame = await handle.owner_frame()
        selectors = []
        while frame and frame.parent_frame:
            owner = await frame.frame_element()
            css = await owner.evaluate("""el => {
                if (el.id) return '#' + CSS.escape(el.id);
                for (const key of ['data-testid','name','title']) {
                    const value = el.getAttribute(key);
                    if (value) return 'iframe[' + key + '=' + CSS.escape(value) + ']';
                }
                return 'iframe';
            }""")
            selectors.append(css)
            frame = frame.parent_frame
        chain = " >> ".join(reversed(selectors))
    frame_root = _frame(view.page, chain) if cached else view.page
    numbered = await element.and_(frame_root.get_by_role("button", name=NUMBER)).count()
    counted = configured or numbered or (role == "button" and NUMBER.match(name or ""))
    if counted and not (cached or step.save_as or saving):
        return element, None
    if counted or missing:
        label = await element.evaluate("""el=>el.getAttribute('aria-label') ||
            el.getAttribute('aria-labelledby')?.split(/ +/).map(id=>el.ownerDocument.getElementById(id)
                ?.textContent).join(' ') || el.innerText || ''""")
        live = " ".join(label.split())
        if counted:
            eligible = configured and (cached or step.save_as) and (test_id or selector)
            if not eligible or step.op != "click" or not numbered:
                raise ValueError("Counted reuse requires a configured button and stable ID.")
            if not NUMBER.match(live) or (name and NUMBER.sub("", name) != NUMBER.sub("", live)):
                raise ValueError("Cannot verify button name.")
            role, name = "button", live
        elif live:
            raise ValueError("Cannot verify button name.")
        else:
            role = name = None
    if not (cached or learning or step.save_as):
        return element, None
    if not intent or not (test_id or selector or (role and name)):
        return element, None
    if any(mask(s) != s or len(s) > 300 for s in (intent, chain, test_id, selector, name) if s):
        raise ValueError("Unsafe control identity.")
    anchor = Locator(page_id, intent, chain, test_id, role or None, name or None, selector)
    if counted and name:
        frame_root = _frame(view.page, chain)
        exact = _role(frame_root, "button", name)
        if test_id:
            exact = exact.and_(frame_root.get_by_test_id(test_id))
        if selector:
            exact = exact.and_(frame_root.locator(selector))
        node = await element.element_handle()
        if await exact.count() != 1 or not await exact.evaluate("(el,ref)=>el===ref", node):
            raise ValueError("Ambiguous control.")
        origin = urlsplit(view.page.url)[:2]
        stable = msgspec.structs.replace(anchor, page_id=0, aria_name=NUMBER.sub("", name))
        require_approval((origin, route, stable), fence(f"{route} / {intent} ({name})"))
        element = exact
    return element, anchor
