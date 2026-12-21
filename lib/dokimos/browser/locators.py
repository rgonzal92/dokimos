"""Resolve, approve and persist a live reference, explicit selector or Intent Locator."""

import re
import sqlite3
from collections.abc import Callable
from functools import reduce
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import Error, FrameLocator, Page
from playwright.async_api import Locator as Element

from dokimos.browser._act import check_value, named_role, parse_selector, safe_identity
from dokimos.browser._checkpoint import FIELDS, Checkpoint, disposed
from dokimos.browser._discovery import panel
from dokimos.browser._refs import absence
from dokimos.browser.snapshot import Snapshot
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.files import read_allowlist
from dokimos.core.models import Locator, MacroStep, opt_str
from dokimos.core.run_events import SHARED_CONTROL
from dokimos.core.sanitize import NUMBER, fence, intent_name, private
from dokimos.store import db
from dokimos.store import navigation as nav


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
        cached = self.cached
        if not (self.anchor or self.frame):
            return None, None
        try:
            with db.write(conn, busy_ms=100):
                # A different connection may have changed the identity during the browser action.
                if cached and nav.get_locator(conn, cached.page_id, cached.intent) != cached:
                    return "unknown", cached.intent
                if self.frame:
                    nav.learn_frame(conn, *self.frame)
                if not self.anchor:
                    return None, None
                if not cached or nav.is_source(conn, cached):
                    nav.upsert_locator(conn, self.anchor)
                    return "stored", self.anchor.intent
                nav.record_hit(conn, cached.page_id, cached.intent)
                if self.anchor != cached:
                    nav.record_heal(conn, self.anchor)
                    return "healed", self.anchor.intent
                return "reused", cached.intent
        except sqlite3.Error as exc:
            if not db.busy(exc):
                raise
            return None, None


def _role(root: Page | FrameLocator | Element, role: Any, name: str | None = None) -> Element:
    return root.get_by_role(role, name=name, exact=True)


def _frame(page: Page, chain: str) -> Page | FrameLocator:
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


_ROWS = "tr,li,[role=row],[role=listitem]"
_EXPLICIT = ("role:", "text:", "css:", "testid:")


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


async def ready_to_click(view: Snapshot, step: MacroStep, *, shared: bool) -> bool:
    root = await panel(view.root(opt_str(step.scope), allow_iframe_owner=False))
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


async def _resolve(
    view: Snapshot, conn: sqlite3.Connection, step: MacroStep, page_id: int
) -> tuple[Element, Locator | None, bool, tuple[str, str] | None, str | None]:
    target, scope = step.target or "", opt_str(step.scope)
    checking = step.op == "check"
    if resolved := view.resolve_ref(target, scope):
        element, role, name = resolved
        if not checking and await element.count() != 1:
            raise ValueError("Stale reference (element unavailable). Take a new snapshot.")
        chain = "" if checking or view.main_ref(target) else await _owner_chain(element)
        return element, None, False, (role, name), chain
    root = await panel(view.root(scope, allow_iframe_owner=False))
    if checking and isinstance(root, Element) and await root.count() != 1:
        raise ValueError("UI check scope unavailable. Take a new snapshot.")
    if target.startswith(_EXPLICIT):
        chain = "" if scope else await _default_chain(view.page, conn, page_id, step)
        element = await _explicit(root if scope else _frame(view.page, chain), target, step)
        info = named_role(target) if opt_str(step.save_as) else None
        if scope and not checking:
            chain = await _owner_chain(element)
        return element, None, False, info, chain
    cached = None if ":" in target or scope or not page_id else nav.get_locator(conn, page_id, target)
    if not cached:
        raise ValueError("Unknown intent. Take a snapshot or use " + ", ".join(_EXPLICIT) + ".")

    chain = await _default_chain(view.page, conn, page_id, step, cached)
    element, exact = await _cached(_frame(view.page, chain), cached, step, conn)
    return element, cached, exact, None, chain


async def _default_chain(
    page: Page, conn: sqlite3.Connection, page_id: int, step: MacroStep, cached: Locator | None = None
) -> str:
    if cached and (cached.frame_chain or not nav.is_source(conn, cached)):
        return cached.frame_chain
    if not (chain := nav.page_frame(conn, page_id)):
        return ""
    root: Page | FrameLocator = page
    target = step.target or ""
    on_page = not cached and await (await _explicit(page, target, step)).count()
    for selector in chain.split(" >> "):
        child = root.frame_locator(selector)
        if cached:
            candidates, _ = await _candidates(root, cached, step)
            conflict = reduce(Element.and_, candidates)
        else:
            conflict = await _explicit(child if on_page else root, target, step)
        if await conflict.count():
            raise ValueError("Ambiguous control in page and frame. Use a Snapshot Ref or scope.")
        root = child
    return "" if on_page else chain


async def _cached(
    frame: Page | FrameLocator, cached: Locator, step: MacroStep, conn: sqlite3.Connection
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
    if matches or step.op == "wait" or not named or len(candidates) == 1 or nav.is_source(conn, cached):
        return exact, True
    await reduce(Element.or_, candidates).first.wait_for(state="attached")
    stable = [item for item in candidates if item is not named and await item.count()]
    element = reduce(Element.and_, stable, named)
    matches = await element.count()
    if stable and not matches:
        nav.mark_regressed(conn, cached)
        raise ValueError("Cannot verify saved role and accessible name.")
    if not stable or not nav.can_repair(conn, cached):
        raise ValueError("Cannot verify saved identity.")
    if matches != 1:
        raise ValueError("Ambiguous control. Take a new snapshot.")
    return element, len(stable) + 1 == len(candidates)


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


async def _approved_button(
    page: Page, route: str | None, element: Element, anchor: Locator, name: str
) -> Element:
    candidates, _ = await _candidates(_frame(page, anchor.frame_chain), anchor, MacroStep("wait"))
    exact = reduce(Element.and_, candidates)
    async with disposed(await element.element_handle()) as node:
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


async def _verified(
    page: Page, element: Element, saved: Locator, chain: str, conn: sqlite3.Connection
) -> tuple[Element, Locator]:
    if (saved.aria_role and saved.aria_name) or not (chain or nav.is_source(conn, saved)):
        return element, saved
    tree = await element.aria_snapshot_json(mode="ai", timeout=500)
    item = tree[0] if len(tree) == 1 and isinstance(tree[0], dict) else {}
    role, name = item.get("role"), item.get("name")
    if not role or not name or not safe_identity(name) or private(name):
        raise ValueError("Cannot verify role and accessible name. Use a fresh Snapshot Ref.")
    named = _role(_frame(page, chain), role, name)
    return element.and_(named), msgspec.structs.replace(saved, aria_role=role, aria_name=name)


async def control(
    view: Snapshot,
    conn: sqlite3.Connection,
    step: MacroStep,
    route: str | None,
    page_id: int,
    *,
    load_cfg: Callable[[], WorkspaceConfig] = load_config,
) -> Control:
    element, cached, exact, ref_info, chain = await _resolve(view, conn, step, page_id)

    save_as = opt_str(step.save_as)

    def finish(el: Element, saved: Locator | None) -> Control:
        if (cached or save_as) and not saved:
            raise ValueError("Cannot save or reuse this control. Use a fresh Snapshot Ref.")
        if saved and chain and not saved.frame_chain:
            saved = msgspec.structs.replace(saved, frame_chain=chain)
        safe = page_id and chain and safe_identity(chain) and not private(chain)
        return Control(el, saved, cached, (page_id, chain) if safe and chain else None)

    learning = ref_info is not None and step.op in {"click", "fill", "select"}
    if chain is None or not page_id or not (cached or save_as or learning):
        return finish(element, None)
    intent = cached.intent if cached else save_as
    try:
        configured = any(c.route == route and c.intent == intent for c in load_cfg().counted_controls)
    except (OSError, ValueError) as exc:
        raise ValueError("Check counted controls in local settings.") from exc
    if configured and step.op != "click":
        raise ValueError("Counted reuse requires a click.")
    attributes = await element.evaluate(
        "(el,rows) => el.closest(rows) ? null : [el.getAttribute('data-testid'), el.id]", _ROWS
    )
    if not attributes:
        return finish(element, None)
    test_id, dom_id = attributes
    role, name = (cached.aria_role, cached.aria_name) if cached else ref_info or ("", "")
    # A unique exact role-and-name match already proves an ordinary non-numbered label.
    can_reuse = exact and not configured
    ordinary = can_reuse and role and name and not NUMBER.match(name.strip())
    possible_button = not ref_info or ref_info[0] == "button"
    numbered = not ordinary and possible_button and await _numbered(view, step, chain, element)
    if cached and can_reuse and not numbered:
        return finish(*await _verified(view.page, element, cached, chain, conn))
    selector = "#" + dom_id if re.fullmatch(r"[a-zA-Z_][\w-]*", dom_id) else None
    intent = intent or intent_name(f"{role}_{name}" if name else test_id or "")
    counted = configured or numbered or (role == "button" and NUMBER.match(name or ""))
    if counted and not (cached or save_as):
        return finish(element, None)
    if counted:
        if not configured or not (test_id or selector) or not numbered:
            raise ValueError("Counted reuse requires a configured button and stable ID.")
        label = await element.evaluate("""el=>el.getAttribute('aria-label') ||
            el.getAttribute('aria-labelledby')?.split(/ +/).map(id=>el.ownerDocument.getElementById(id)
                ?.textContent).join(' ') || el.innerText || ''""")
        live = " ".join(label.split())
        if not NUMBER.match(live) or (name and NUMBER.sub("", name) != NUMBER.sub("", live)):
            raise ValueError("Cannot verify button name.")
        role, name = "button", live
    if not intent or not (test_id or selector or (role and name)):
        return finish(element, None)
    if not all(safe_identity(s) for s in (intent, chain, test_id, selector, name) if s):
        raise ValueError("Unsafe control identity.")
    anchor = Locator(page_id, intent, chain, test_id, role or None, name or None, selector)
    if counted and name:
        element = await _approved_button(view.page, route, element, anchor, name)
    return finish(element, anchor)


async def _matches(view: Snapshot, element: Element, value: str) -> bool:
    if value in ("valid", "invalid", "retained"):
        return await view.check_fill(element, value)
    if value in ("visible", "hidden"):
        return await element.is_visible() == (value == "visible")
    if value in ("disabled", "enabled"):
        return await element.is_enabled() == (value == "enabled")
    if value == "editable":
        return await element.is_editable()
    if value == "readonly":
        script = "el => el.readOnly === true || el.getAttribute('aria-readonly') === 'true'"
        return bool(await element.evaluate(script))
    if value in ("checked", "unchecked"):
        return await element.is_checked() == (value == "checked")
    if value in ("pressed", "expanded"):
        return await element.get_attribute("aria-" + value) == "true"
    if value.startswith("count="):
        return await element.count() == int(value[6:])
    if value.startswith("text="):
        return await element.is_visible() and bool(
            await element.evaluate(
                r"""(el, [fields, expected]) => {
                    if (el.closest(fields) || el.querySelector(fields)) throw new Error();
                    return el.innerText?.trim().replace(/\s+/g, ' ') === expected;
                }""",
                [FIELDS, value[5:].strip()],
            )
        )
    raise ValueError("Invalid UI check.")


class CheckFailed(ValueError):
    pass


async def check_targets(
    view: Snapshot, conn: sqlite3.Connection, steps: list[MacroStep], page_id: int
) -> None:
    """Reject ambiguous selectors before a check-only batch starts. Recheck at execution."""
    for position, step in enumerate(steps, 1):
        if not (step.target or "").startswith(_EXPLICIT):
            continue
        if check_value(step).startswith("count="):
            continue
        element, *_ = await _resolve(view, conn, step, page_id)
        if await element.count() > 1:
            raise ValueError(
                f"UI check unavailable. Step {position} matches several elements. "
                "Use a fresh Snapshot Ref for the intended one."
            )


async def check(
    view: Snapshot, conn: sqlite3.Connection, step: MacroStep, page_id: int, checkpoint: Checkpoint | None
) -> None:
    value = check_value(step)
    try:
        element, cached, _, _, chain = await _resolve(view, conn, step, page_id)
        frame = _frame(view.page, chain or "")
        if isinstance(frame, FrameLocator) and not await frame.owner.is_visible():
            raise ValueError("UI check frame unavailable. Verify readiness.")
        if cached and await element.evaluate_all("(els,rows)=>els.some(el=>el.closest(rows))", _ROWS):
            raise ValueError("Verify the row using a fresh Snapshot Ref.")
        if cached and not absence(step) and not await element.count():
            raise CheckFailed("UI check failed (target absent).")
        if checkpoint and await element.count() == 1 and await element.is_visible():
            await checkpoint.reveal(view, element, step)
        if await _matches(view, element, value):
            return
    except Error:
        raise ValueError("UI check unavailable. Verify target and readiness.") from None
    raise CheckFailed(f"UI check failed ({value.partition('=')[0]}).")
