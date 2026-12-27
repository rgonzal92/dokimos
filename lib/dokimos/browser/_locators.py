"""Own Intent Locators: find, approve, repair and save the control that a step names."""

import asyncio
import re
import sqlite3
from collections.abc import Callable
from contextlib import suppress
from functools import reduce
from typing import Any
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import Error, FrameLocator, Page
from playwright.async_api import Locator as Element

from dokimos.browser._act import parse_selector, safe_identity
from dokimos.browser._handles import FIELDS, control_snapshot, disposed
from dokimos.browser._roles import named_role
from dokimos.browser._snapshot import Snapshot
from dokimos.core.config import App, WorkspaceConfig
from dokimos.core.files import require_approval
from dokimos.core.models import Locator, MacroStep, absence, opt_str
from dokimos.core.report import SHARED_CONTROL
from dokimos.core.sanitize import NUMBER, fence, intent_name, mask, private
from dokimos.store import navigation as nav


class Control(msgspec.Struct, frozen=True):
    element: Element
    anchor: Locator | None = None
    cached: Locator | None = None
    frame: tuple[int, str] | None = None


def _role(
    root: Page | FrameLocator | Element, role: Any, name: str | None = None, *, include_hidden: bool = False
) -> Element:
    return root.get_by_role(role, name=name, exact=True, include_hidden=include_hidden)


def in_frame(page: Page, chain: str) -> Page | FrameLocator:
    root: Page | FrameLocator = page
    for selector in chain.split(" >> ") if chain else ():
        root = root.frame_locator(selector)
    return root


async def _owner_chain(element: Element) -> str | None:
    async with disposed(await element.element_handle()) as handle:
        frame = await handle.owner_frame()
        selectors = []
        while frame and frame.parent_frame:
            async with disposed(await frame.frame_element()) as owner:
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


ROWS = "tr,li,[role=row],[role=listitem]"
EXPLICIT = ("role:", "text:", "css:", "testid:")


async def _explicit(root: Page | FrameLocator | Element, target: str, step: MacroStep) -> Element:
    prefix, value = parse_selector(target, step.op == "check")
    if prefix == "css":
        return root.locator(value)
    if prefix == "testid":
        return root.get_by_test_id(value)
    role = named_role(target)
    element = _role(root, *role) if role else root.get_by_text(value, exact=True)
    if step.op != "check":
        return element
    fields = f":is({FIELDS})"
    safe = f":not({fields}):not(:has({fields}))"
    if role:
        safe += ",:is(input:not([type=submit],[type=button],[type=reset]),textarea,select,[aria-label])"
    safe = f":is({safe}):not({fields} *)"
    if absence(step):
        if role:
            excluded = _role(root, role[0]).and_(root.locator(f":not({safe})"))
        else:
            excluded = root.locator(
                "textarea,select,[contenteditable],[role=textbox],[role=spinbutton],"
                "input:is([type=submit],[type=button],[type=reset])"
            )
        if await excluded.count():
            raise ValueError("Use a test ID or simple CSS to check absence around private fields.")
    return element.and_(root.locator(safe))


async def _candidates(
    frame: Page | FrameLocator, cached: Locator, step: MacroStep
) -> tuple[list[Element], Element | None]:
    candidates = []
    named = None
    if cached.test_id:
        candidates.append(frame.get_by_test_id(cached.test_id))
    if cached.aria_role and cached.aria_name:
        if step.op == "click" and cached.aria_role == "button" and NUMBER.match(cached.aria_name):
            suffix = re.escape(NUMBER.sub("", cached.aria_name))
            named = frame.get_by_role("button", name=re.compile(NUMBER.pattern + suffix + "$"))
        else:
            named = await _explicit(frame, f"role:{cached.aria_role}:{cached.aria_name}", step)
        candidates.append(named)
    elif cached.aria_role:
        candidates.append(_role(frame, cached.aria_role))
    elif cached.aria_name:
        candidates.append(frame.get_by_label(cached.aria_name, exact=True))
    if selector := cached.stable_selector:
        if selector.startswith("text:"):
            candidates.append(await _explicit(frame, selector, step))
        elif selector.startswith("label:"):
            candidates.append(frame.get_by_label(selector[6:], exact=True))
        else:
            candidates.append(frame.locator(selector))
    if not candidates:
        raise ValueError("Missing saved identity.")
    return candidates, named


async def _counted_name(element: Element, name: str | None) -> str:
    label = await element.evaluate("""el=>el.getAttribute('aria-label') ||
        el.getAttribute('aria-labelledby')?.split(/ +/).map(id=>el.ownerDocument.getElementById(id)
            ?.textContent).join(' ') || el.innerText || ''""")
    live = " ".join(label.split())
    if not NUMBER.match(live) or (name and NUMBER.sub("", name) != NUMBER.sub("", live)):
        raise ValueError("Cannot verify button name.")
    return live


class LocatorResolver:
    """Find the control that a step names on the page it started from.

    `route` and `page_id` stay those of the last `arrive`, even if the step then navigates. After
    `ignore_saved` there is no `page_id`, so no Intent Locator is read or learned.
    """

    def __init__(
        self, view: Snapshot, conn: sqlite3.Connection, app: App, load_cfg: Callable[[], WorkspaceConfig]
    ) -> None:
        self._view, self._conn, self._app, self._load_cfg = view, conn, app, load_cfg
        self._page = view.page
        self._data_version = None
        self._known: tuple[str, str | None, int] = ("", None, 0)
        self.route: str | None = None
        self.page_id = 0

    def location(self) -> tuple[str, str | None, int]:
        """Return the current URL without its query, its route and its page ID."""
        if not self._app.allowed(self._page.url):
            return "", None, 0
        url = mask(urlsplit(self._page.url)._replace(query="", fragment="").geturl())
        version = self._conn.execute("PRAGMA data_version").fetchone()[0]
        if self._known[0] == url and self._data_version == version:
            return self._known
        route, page_id = nav.locate(self._conn, url)
        if route is None or page_id:
            self._data_version = version
            self._known = url, route, page_id
        return url, route, page_id

    def arrive(self) -> None:
        _, self.route, self.page_id = self.location()

    def ignore_saved(self) -> None:
        self.page_id = 0

    def intents(self) -> list[str]:
        return [item.intent for item in nav.list_locators(self._conn, self.location()[2])]

    def commit(self, used: Control) -> tuple[str | None, str | None]:
        return nav.commit_locator(self._conn, used.anchor, used.cached, used.frame)

    def _seeded(self, saved: Locator) -> bool:
        return nav.is_source(self._conn, saved)

    async def ready_to_click(self, step: MacroStep, *, shared: bool) -> bool:
        root = await self._view.search_root(opt_str(step.scope))
        target = await _explicit(root, step.target or "", step)
        if await target.count() != 1 or not await target.is_visible() or not await target.is_enabled():
            return False
        versioned = await target.evaluate(
            """(el, pattern) => new RegExp(pattern, 'i').test(
                el.closest('button,[role=button]')?.innerText
            )""",
            SHARED_CONTROL,
            timeout=500,
        )
        return versioned is shared

    async def _resolve_explicit(
        self, step: MacroStep, root: Page | Element, *, planning: bool
    ) -> tuple[Element, str | None]:
        target, scope = step.target or "", opt_str(step.scope)
        if scope:
            element = await _explicit(root, target, step)
            return element, await _owner_chain(element) if self.page_id and step.op != "check" else ""
        if step.op == "wait" and not planning and nav.page_frame(self._conn, self.page_id):
            return await self._wait_explicit(step)
        default, chain = await self._default_root(step)
        return await _explicit(default, target, step), chain

    async def _wait_explicit(self, step: MacroStep) -> tuple[Element, str]:
        while True:
            root, chain = await self._default_root(step)
            element = await _explicit(root, step.target or "", step)
            if (await element.count() > 1 or await element.is_visible()) and (
                chain == await self._default_chain(step)
            ):
                return element, chain
            await asyncio.sleep(0.05)

    async def resolve(
        self, step: MacroStep, *, planning: bool = False
    ) -> tuple[Element, Locator | None, bool, tuple[str, str] | None, str | None]:
        target, scope = step.target or "", opt_str(step.scope)
        checking = step.op == "check"
        if resolved := self._view.resolve_ref(target, scope, absent=absence(step)):
            element, role, name = resolved
            if not checking and await element.count() != 1:
                raise ValueError("Stale reference (element unavailable). Take a new snapshot.")
            framed = self.page_id and not checking and not self._view.main_ref(target)
            chain = await _owner_chain(element) if framed else ""
            return element, None, False, (role, name), chain
        root = await self._view.search_root(scope)
        if checking and isinstance(root, Element) and await root.count() != 1:
            raise ValueError("UI check scope unavailable. Take a new snapshot.")
        if target.startswith(EXPLICIT):
            element, chain = await self._resolve_explicit(step, root, planning=planning)
            info = named_role(target) if opt_str(step.save_as) else None
            return element, None, False, info, chain
        cached = None
        if self.page_id and ":" not in target and not scope:
            cached = nav.get_locator(self._conn, self.page_id, target)
        if not cached:
            raise ValueError("Unknown intent. Take a snapshot or use " + ", ".join(EXPLICIT) + ".")

        chain = await self._default_chain(step, cached)
        element, exact = await self._cached(in_frame(self._page, chain), cached, step, planning)
        return element, cached, exact, None, chain

    async def _default_root(self, step: MacroStep) -> tuple[Page | FrameLocator | Element, str]:
        """Return where a target that is not saved is searched, and the stored frame it is in."""
        if scope := opt_str(step.scope):
            return await self._view.search_root(scope), ""
        chain = await self._default_chain(step)
        return in_frame(self._page, chain), chain

    async def _default_chain(self, step: MacroStep, cached: Locator | None = None) -> str:
        if cached and (cached.frame_chain or not self._seeded(cached)):
            return cached.frame_chain
        if not (chain := nav.page_frame(self._conn, self.page_id)):
            return ""
        root: Page | FrameLocator = self._page
        target = step.target or ""
        on_page = not cached and await (await _explicit(self._page, target, step)).count()
        for selector in chain.split(" >> "):
            child = root.frame_locator(selector)
            if cached:
                candidates, _ = await _candidates(root, cached, step)
                conflict = reduce(Element.and_, candidates)
            elif on_page or root is not self._page:
                conflict = await _explicit(child if on_page else root, target, step)
            else:
                root = child
                continue
            if await conflict.count():
                raise ValueError("Ambiguous control in page and frame. Use a Snapshot Ref or scope.")
            root = child
        return "" if on_page else chain

    async def _cached(
        self, frame: Page | FrameLocator, cached: Locator, step: MacroStep, planning: bool
    ) -> tuple[Element, bool]:
        candidates, named = await _candidates(frame, cached, step)
        exact = reduce(Element.and_, candidates)
        matches = await exact.count()
        if step.op == "check":
            if not matches and absence(step) and await reduce(Element.or_, candidates).count():
                raise ValueError("Cannot verify saved identity.")
            return exact, True
        if matches > 1:
            raise ValueError("Ambiguous control. Take a new snapshot.")
        if matches or step.op == "wait" or not named or len(candidates) == 1 or self._seeded(cached):
            return exact, True
        await reduce(Element.or_, candidates).first.wait_for(state="attached")
        stable = [item for item in candidates if item is not named and await item.count()]
        element = reduce(Element.and_, stable, named)
        matches = await element.count()
        if stable and not matches:
            if not planning:
                nav.mark_regressed(self._conn, cached)
            raise ValueError("Cannot verify saved role and accessible name.")
        if not stable or not nav.can_repair(self._conn, cached):
            raise ValueError("Cannot verify saved identity.")
        if matches != 1:
            raise ValueError("Ambiguous control. Take a new snapshot.")
        return element, len(stable) + 1 == len(candidates)

    async def _approved_button(self, element: Element, anchor: Locator, name: str) -> Element:
        candidates, _ = await _candidates(in_frame(self._page, anchor.frame_chain), anchor, MacroStep("wait"))
        exact = reduce(Element.and_, candidates)
        async with disposed(await element.element_handle()) as node:
            if await exact.count() != 1 or not await exact.evaluate("(el,ref)=>el===ref", node):
                raise ValueError("Ambiguous control.")
        origin = urlsplit(self._page.url)[:2]
        stable = msgspec.structs.replace(anchor, page_id=0, aria_name=NUMBER.sub("", name))
        require_approval((origin, self.route, stable), fence(f"{self.route} / {anchor.intent} ({name})"))
        return exact

    async def _numbered(self, step: MacroStep, chain: str, element: Element) -> int:
        """Ref and scope locators start at the main page even when their element is framed."""
        via_snapshot = opt_str(step.scope) or self._view.resolve_ref(step.target or "", None)
        root = self._page if via_snapshot else in_frame(self._page, chain)
        buttons = root.get_by_role("button", name=NUMBER)
        return await element.and_(buttons.or_(buttons.locator("*"))).count()

    async def _verified(self, element: Element, saved: Locator, chain: str) -> tuple[Element, Locator]:
        if (saved.aria_role and saved.aria_name) or not (chain or self._seeded(saved)):
            return element, saved
        tree = await control_snapshot(self._page, element)
        item = tree[0] if len(tree) == 1 and isinstance(tree[0], dict) else {}
        role, name = item.get("role"), item.get("name")
        if not role or not name or not safe_identity(name) or private(name):
            raise ValueError("Cannot verify role and accessible name. Use a fresh Snapshot Ref.")
        named = _role(in_frame(self._page, chain), role, name)
        return element.and_(named), msgspec.structs.replace(saved, aria_role=role, aria_name=name)

    def _configured(self, step: MacroStep, intent: str | None) -> bool:
        try:
            rules = self._load_cfg().counted_controls
            configured = any(rule.route == self.route and rule.intent == intent for rule in rules)
        except (OSError, ValueError) as exc:
            raise ValueError("Check counted controls in local settings.") from exc
        if configured and step.op != "click":
            raise ValueError("Counted reuse requires a click.")
        return configured

    async def control(self, step: MacroStep) -> Control:
        element, cached, exact, ref_info, chain = await self.resolve(step)

        save_as = opt_str(step.save_as)

        def finish(el: Element, saved: Locator | None) -> Control:
            if (cached or save_as) and not saved:
                raise ValueError("Cannot save or reuse this control. Use a fresh Snapshot Ref.")
            if saved and chain and not saved.frame_chain:
                saved = msgspec.structs.replace(saved, frame_chain=chain)
            safe = self.page_id and chain and safe_identity(chain) and not private(chain)
            return Control(el, saved, cached, (self.page_id, chain) if safe and chain else None)

        learning = ref_info is not None and step.op in {"click", "fill", "select"}
        if chain is None or not self.page_id or not (cached or save_as or learning):
            return finish(element, None)
        intent = cached.intent if cached else save_as
        configured = self._configured(step, intent)
        attributes = await element.evaluate(
            "(el,rows) => el.closest(rows) ? null : [el.getAttribute('data-testid'), el.id]", ROWS
        )
        if not attributes:
            return finish(element, None)
        test_id, dom_id = attributes
        role, name = (cached.aria_role, cached.aria_name) if cached else ref_info or ("", "")
        # A unique exact role-and-name match already proves an ordinary non-numbered label.
        can_reuse = exact and not configured
        ordinary = can_reuse and role and name and not NUMBER.match(name.strip())
        possible_button = not ref_info or ref_info[0] == "button"
        numbered = not ordinary and possible_button and await self._numbered(step, chain, element)
        if cached and can_reuse and not numbered:
            return finish(*await self._verified(element, cached, chain))
        selector = "#" + dom_id if re.fullmatch(r"[a-zA-Z_][\w-]*", dom_id) else None
        intent = intent or intent_name(f"{role}_{name}" if name else test_id or "")
        counted = configured or numbered or (role == "button" and NUMBER.match(name or ""))
        if counted and not (cached or save_as):
            return finish(element, None)
        if counted:
            if not configured or not (test_id or selector) or not numbered:
                raise ValueError("Counted reuse requires a configured button and stable ID.")
            role, name = "button", await _counted_name(element, name)
        known = intent and (test_id or selector or (role and name))
        if not known or not all(safe_identity(s) for s in (intent, chain, test_id, selector, name) if s):
            return finish(element, None)
        anchor = Locator(self.page_id, intent, chain, test_id, role or None, name or None, selector)
        if counted and name:
            element = await self._approved_button(element, anchor, name)
        return finish(element, anchor)

    def wait_root(self, step: MacroStep) -> str:
        target, scope = step.target or "", opt_str(step.scope)
        if not scope and self.page_id:
            if target.startswith(EXPLICIT) and nav.page_frame(self._conn, self.page_id):
                return "main page and stored frame"
            if ":" not in target and (cached := nav.get_locator(self._conn, self.page_id, target)):
                if cached.frame_chain or (self._seeded(cached) and nav.page_frame(self._conn, self.page_id)):
                    return "stored frame"
        return self._view.describe_root(scope, target)

    async def ambiguous_wait(self, step: MacroStep) -> str:
        """Describe the count and scope without repeating Playwright's locator diagnostics."""
        target, scope = step.target or "", opt_str(step.scope)
        where, matches = self._view.describe_root(scope, target), 0
        if target.startswith(EXPLICIT):
            with suppress(Error, TimeoutError, ValueError):
                async with asyncio.timeout(1):
                    root, chain = await self._default_root(step)
                    where = "frame" if chain else where
                    matches = await (await _explicit(root, target, step)).count()
        count = f" ({matches})" if matches > 1 else ""
        return f"Several elements{count} match in {where}. Use a unique target."

    async def wait_diagnostic(
        self, text: str | msgspec.UnsetType, error: str, step: MacroStep
    ) -> tuple[str | msgspec.UnsetType, str]:
        await self._view.documents.check()
        had_refs = self._view.has_refs
        hint = await self._explain_wait(step)
        await self._view.documents.check()
        if isinstance(text, str) and not self._view.is_current(text):
            return msgspec.UNSET, error + " The page changed. Take a fresh browser_snapshot for a unique Ref."
        if text is msgspec.UNSET and not self._view.has_refs:
            hint = ("" if had_refs else hint) + (
                " No Snapshot is active for this page. Take a fresh browser_snapshot for a unique Ref."
            )
        return text, error + hint

    async def _explain_wait(self, step: MacroStep) -> str:
        """Give safe clues for a role or text wait, using only delivered Refs."""
        target = step.target or ""
        if target.startswith("text:"):
            return self._view.ref_hint(None, target.removeprefix("text:"))
        if not (role := named_role(target)):
            return ""
        hint = ""
        with suppress(Error, TimeoutError, ValueError):
            async with asyncio.timeout(1):
                root, _ = await self._default_root(step)
                exposed = await _role(root, *role).count()
                if exposed == 1:
                    return ""
                concealed = _role(root, *role, include_hidden=True).filter(visible=True)
                if not exposed and await concealed.count():
                    hint = " The control is visible but hidden from role selectors."
        return hint + self._view.ref_hint(*role)
