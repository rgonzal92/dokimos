"""Resolve a live reference, explicit selector or remembered control."""

import re
from typing import Any

import msgspec
from playwright.async_api import FrameLocator, Page
from playwright.async_api import Locator as Element

from dokimos.browser.snapshot import Snapshot
from dokimos.core.models import Locator, MacroStep
from dokimos.core.sanitize import mask


def _role(root: Page | FrameLocator | Element, role: Any, name: str | None = None) -> Element:
    return root.get_by_role(role, name=name, exact=True)


def _frame(page: Page, chain: str) -> Page | FrameLocator:
    root: Page | FrameLocator = page
    if chain:
        for selector in chain.split(" >> "):
            root = root.frame_locator(selector)
    return root


async def resolve(
    view: Snapshot, step: MacroStep, cached: Locator | None, counted: bool
) -> tuple[Element, Locator | None]:
    target = step.target or ""
    root = view.root(step.scope)
    if target in view.refs:
        if step.scope:
            raise ValueError("Use the reference alone. It already includes its scope.")
        element = view.page.get_by_ref(target.split(":")[1])
        if await element.count() != 1:
            raise ValueError("Stale reference. Take a new snapshot.")
        return element, None
    if re.fullmatch(r"(?:s\d+:)?(?:f\d+(?:e\d+)?|e\d+)", target):
        raise ValueError("Stale reference. Take a new snapshot.")
    prefix, _, value = target.partition(":")
    if value:
        if prefix == "testid":
            return root.get_by_test_id(value), None
        if prefix == "text":
            return root.get_by_text(value, exact=True), None
        if prefix == "css":
            return root.locator(value), None
        if prefix == "role":
            role, _, name = value.partition(":")
            if role and name:
                return _role(root, role, name), None
    if prefix in ("role", "text", "css", "testid"):
        raise ValueError("Invalid selector.")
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
    if candidates:
        # Wait for the control to mount, even if its test ID has already changed.
        attached = candidates[0]
        for fallback in candidates[1:]:
            attached = attached.or_(fallback)
        if step.op == "wait":
            attached = attached.filter(visible=True)
        await attached.first.wait_for(state="attached", timeout=4000 if step.op == "wait" else 1000)
    surviving = [item for item in candidates if await item.count()]
    if not surviving:
        raise ValueError("Saved control unavailable. Take a new snapshot.")
    changed = len(surviving) != len(candidates)
    missing_name = named is not None and named not in surviving
    flexible = False
    if missing_name and cached.aria_role:
        match = re.fullmatch(r"[0-9]+\s+(\S.*)", cached.aria_name or "")
        if counted and step.op == "click" and cached.aria_role == "button" and match:
            flexible = True
            pattern = re.compile(r"^[0-9]+\s+" + re.escape(match[1]) + "$")
            surviving.append(frame.get_by_role("button", name=pattern))
        else:
            surviving.append(_role(frame, cached.aria_role))
    element = surviving[0]
    for other in surviving[1:]:
        element = element.and_(other)
    if await element.count() != 1:
        raise ValueError("Ambiguous control. Take a new snapshot.")
    if missing_name:
        label = await element.evaluate("""el=>el.getAttribute('aria-label') ||
            el.getAttribute('aria-labelledby')?.split(/ +/).map(id=>el.ownerDocument.getElementById(id)
                ?.textContent).join(' ') || el.innerText || ''""")
        name = " ".join(label.split())
        if name or flexible:
            element = element.and_(_role(frame, "button", name))
            if not flexible or not name or not await element.count() or mask(name) != name:
                raise ValueError("Cannot verify button name.")
            cached = msgspec.structs.replace(cached, aria_name=name)
    return element, cached if changed else None


async def anchors(
    view: Snapshot, element: Element, page_id: int, step: MacroStep, previous: Locator | None
) -> Locator | None:
    test_id, dom_id = await element.evaluate("el => [el.getAttribute('data-testid'), el.id]")
    selector = "#" + dom_id if re.fullmatch(r"[a-zA-Z_][\w-]*", dom_id) else None
    if previous:
        intent, chain = previous.intent, previous.frame_chain
        role, name = previous.aria_role, previous.aria_name
        if role and name and not await element.and_(_role(_frame(view.page, chain), role, name)).count():
            role = name = None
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
    if not intent or not (test_id or selector or (role and name)):
        return None
    if any(mask(s) != s or len(s) > 300 for s in (intent, chain, test_id, selector, name) if s):
        return None
    return Locator(page_id, intent, chain, test_id, role or None, name or None, selector)
