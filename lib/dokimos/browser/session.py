"""One persistent browser per MCP connection."""

import asyncio
import re
import sqlite3
import tempfile
from contextlib import AsyncExitStack, suppress
from itertools import count
from pathlib import Path
from secrets import randbits
from urllib.parse import urljoin, urlsplit

import msgspec
from playwright.async_api import Error, Page
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser import auth, locators
from dokimos.browser.monitors import Monitor
from dokimos.browser.snapshot import Snapshot
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.models import MacroStep, StepResult
from dokimos.core.sanitize import fence, mask
from dokimos.store import db
from dokimos.store import navigation as nav
from dokimos.store.findings import normalize_route

SAVED_EXPIRY = "Saved sign-in unverified. Check auth status --live with permission."
TAB_STOP = (
    "Popup request or extra page detected. Browser actions stopped. Document unverified. "
    "An approved reset closes all managed tabs. Never replay."
)


def _save_png(run_id: str, prefix: str, png: bytes) -> str:
    runs = Path(".dokimos/runs")
    folder = runs / run_id
    for directory in (runs, folder):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("Unsafe screenshot folder.")
    with tempfile.NamedTemporaryFile(
        dir=folder, prefix=f"{prefix}-{db.now_ms()}-", suffix=".png", delete=False
    ) as stream:
        stream.write(png)
        return str(folder / Path(stream.name).name)


class BrowserSession:
    def __init__(self, cfg: WorkspaceConfig, conn: sqlite3.Connection):
        self.cfg = cfg
        self.generations = count(randbits(40) + 1)
        self.conn = conn
        self.resources: AsyncExitStack | None = None
        self.reload_auth = True
        self.expired = False
        self.reset_error: str | None = None

    async def close(self) -> None:
        if self.resources:
            stack, self.resources = self.resources, None
            await stack.aclose()

    def bind(self, stack: AsyncExitStack, page: Page) -> None:
        self.page = page
        page.set_default_timeout(4000)
        page.set_default_navigation_timeout(30000)
        self.view = Snapshot(page, self.generations, self.cfg.field_state)
        stack.push_async_callback(self.view.close)
        self.monitor = Monitor(page, self.cfg.app, testing=True)
        stack.callback(self.monitor.close)
        self.expiry_hint = SAVED_EXPIRY if self.reload_auth else "Temporary browser. Check saved sign-in."
        self.location: tuple[str, str | None, int] = ("", None, 0)
        self.expired = False
        self.resources = stack.pop_all()

    async def reset(self, reload_auth: bool = True) -> str:
        self.reset_error = "Reset failed. Get approval before retrying browser_reset."
        self.reload_auth = reload_auth
        await self.close()
        previous = getattr(self, "monitor", None)
        async with AsyncExitStack() as stack:
            path = stack.enter_context(auth.profile(self.cfg)) if reload_auth else ""
            manager = auth.browser_page(self.cfg, path, self.cfg.browser.headless)
            self.bind(stack, await stack.enter_async_context(manager))
        self.reset_error = None
        if previous and previous.unassigned:
            return "\n" + " ".join(f"{k}={v}" for k, v in sorted(previous.unassigned.items()))
        return ""

    def _blocked_reason(self) -> str | None:
        if self.expired:
            return self.expiry_hint
        if self.reset_error:
            return self.reset_error
        return TAB_STOP if hasattr(self, "monitor") and self.monitor.stopped else None

    def _single_page(self) -> None:
        if self.monitor.stopped:
            raise ValueError(TAB_STOP)

    async def _check_page(self) -> None:
        self.expired = self.monitor.expired or self.cfg.app.signing_in(self.page.url)
        if self.expired or self.page.is_closed():
            await self.close()
            raise ValueError(self.expiry_hint if self.expired else "Window closed. Call browser_reset.")
        if self.page.url != "about:blank" and not self.cfg.app.allowed(self.page.url):
            raise ValueError("Outside configured application. Call browser_reset.")
        await self.monitor.watch_windows(self.page)

    def _location(self) -> tuple[str, str | None, int]:
        if not self.cfg.app.allowed(self.page.url):
            return "", None, 0
        url = mask(urlsplit(self.page.url)._replace(query="", fragment="").geturl())
        if self.location[0] == url:
            return self.location
        route = normalize_route(url)
        with db.write(self.conn):
            page_id = nav.ensure_page(self.conn, route)
            nav.learn_route_sample(self.conn, route, url, "browser")
        self.location = url, route, page_id
        return self.location

    async def snapshot(
        self,
        scope: str | None = None,
        max_lines: int = 55,
        cursor: str | None = None,
        find: str | None = None,
    ) -> str:
        if reason := self._blocked_reason():
            raise ValueError(reason)
        if not self.resources:
            await self.reset(self.reload_auth)
        self._single_page()
        await self._check_page()
        intents = []
        if cursor is None and find is None:
            intents = [item.intent for item in nav.list_locators(self.conn, self._location()[2])]
        text = await self.view.capture(intents, scope, max_lines, cursor, find)
        self._single_page()
        return text

    async def _control(self, step: MacroStep, page_id: int, saving: bool) -> tuple[MacroStep, str | None]:
        target = step.target or ""
        ref = target in self.view.refs
        cached = None if ref or ":" in target else nav.get_locator(self.conn, page_id, target)
        element, anchor = await locators.control(self.view, step, self.location, cached, saving)
        self._single_page()
        if step.save_as and not anchor:
            raise ValueError("No stable anchor for this control.")
        if saving and (step.scope or (ref and not anchor)):
            raise ValueError("Use a stable target to save this macro.")
        if step.op == "wait":
            await element.wait_for(state="visible")
        elif step.op == "click":
            await element.click()
        elif step.value is None:
            raise ValueError("This step requires a value.")
        elif step.op == "fill":
            if saving and await element.evaluate("""el =>
                /password|secret|token|one-time-code|cc-|pin/i.test(
                    [el.type, el.name, el.id, el.autocomplete, el.getAttribute('aria-label')].join(' '))"""):
                raise ValueError("Cannot save sensitive fields in a macro.")
            self._single_page()
            await element.fill(step.value)
        elif step.op == "select":
            await element.select_option(step.value)
        elif step.op == "press":
            await element.press(step.value)
        else:
            raise ValueError("Unknown operation.")
        if not (anchor or cached):
            return step, None
        with db.write(self.conn):
            if cached:
                # A different connection may have changed the identity during the browser action.
                if nav.get_locator(self.conn, page_id, target) != cached:
                    return step, "unknown"
                if not nav.record_hit(self.conn, page_id, target):
                    return step, "unknown"
                outcome = "reused"
            if anchor and cached and anchor != cached:
                nav.record_heal(
                    self.conn, anchor, a11y_regressed=bool(cached.aria_name and not anchor.aria_name)
                )
                outcome = "healed"
            elif anchor and not cached:
                nav.upsert_locator(self.conn, anchor)
                outcome = "stored"
        if anchor:
            step = msgspec.structs.replace(step, target=anchor.intent, save_as=None)
        return step, outcome

    async def _observe(self, step: MacroStep) -> StepResult:
        self.view.cancelled, self.view.cursor = self.view.cursor, None
        self.monitor.executing = True
        pin = self.view.pin
        state = None
        try:
            await self._check_page()
            if pin and load_config().field_state == pin.rule:
                async with asyncio.timeout(3):
                    observed = await pin.observe(step.target or "")
                await self._check_page()
                if (
                    pin is self.view.pin
                    and not self.monitor.stopped
                    and load_config().field_state == pin.rule
                ):
                    state = observed
        except (Error, OSError, ValueError, TypeError, TimeoutError, KeyError):
            state = None
        finally:
            _, counts = self.monitor.drain()
        if state is None:
            self.view.release()
            reason = self._blocked_reason() or "Field state unknown. Check the private rule and fresh ref."
            return StepResult(False, 0, "", auth_expired=self.expired, error=reason, evidence=counts)
        return StepResult(True, 1, "", field_state=state, evidence=counts)

    async def act(
        self,
        steps: list[MacroStep],
        run_id: str = "local",
        screenshot: bool = False,
        save_macro: str | None = None,
    ) -> StepResult:
        def blocked(reason: str) -> StepResult:
            events = self.monitor.take_documents() if hasattr(self, "monitor") else None
            return StepResult(False, 0, "", auth_expired=self.expired, error=reason, evidence=events or None)

        if not 1 <= len(steps) <= 20 or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,79}", run_id):
            raise ValueError("Use 1 to 20 steps and a simple run ID.")
        if reason := self._blocked_reason():
            return blocked(reason)
        if any(step.op == "field_state" for step in steps):
            step = steps[0]
            if (
                len(steps) != 1
                or not step.target
                or screenshot
                or save_macro is not None
                or step != MacroStep("field_state", step.target)
            ):
                return blocked("Use field_state alone with only a target ref and no screenshot or macro.")
            if not self.resources:
                return blocked("Field state needs a current snapshot.")
            return await self._observe(step)
        for step in steps:
            blank = not (step.target or "").strip()
            if step.op == "goto" and (blank or step.scope is not None or step.value is not None):
                return blocked("Put goto URL in target. Omit scope and value.")
            if blank:
                if step.op == "wait":
                    return blocked("Give wait a visible target like text:Details.")
                if step.op == "press" and step.scope is not None:
                    return blocked("Scoped press needs a target and a key in value.")
        if save_macro is not None:
            data = msgspec.json.encode((save_macro, steps)).decode()
            unsafe = any(
                s.op == "eval" or (s.op == "goto" and re.search(r"[?#]", s.target or "")) for s in steps
            )
            if not save_macro.strip() or mask(data) != data or unsafe:
                raise ValueError("Use a macro name and omit scripts and sensitive values.")
        if not self.resources:
            await self.reset(self.reload_auth)
        self.monitor.executing = True
        try:
            return await self._execute(steps, run_id, screenshot, save_macro)
        finally:
            if self.monitor.executing:
                self.monitor.drain()

    async def _execute(
        self, steps: list[MacroStep], run_id: str, screenshot: bool, save_macro: str | None
    ) -> StepResult:
        self.view.cancelled, self.view.cursor = self.view.cursor, None
        done: list[MacroStep] = []
        healed: list[str] = []
        cache: list[tuple[int, str]] = []
        values: list[str] = []
        error = path = None
        url, route, page_id = self._location()
        try:
            for position, step in enumerate(steps, 1):
                await self._check_page()
                self._single_page()
                if step.op == "goto":
                    dest = urljoin(url or self.cfg.app.base_url, step.target or "")
                    if not step.target or not self.cfg.app.allowed(dest):
                        raise ValueError("Navigation blocked. Use a configured application URL.")
                    await self.page.goto(dest, wait_until="domcontentloaded")
                elif step.op == "eval":
                    script = step.value or step.target
                    if not script:
                        raise ValueError("Provide a script.")
                    async with asyncio.timeout(5):
                        result = await self.view.root(step.scope).evaluate(script)
                    values.append(fence(msgspec.json.encode(result).decode(), 10, 1000))
                elif step.op == "press" and not step.target and step.value:
                    await self.page.keyboard.press(step.value)
                else:
                    async with asyncio.timeout(4 if step.op == "wait" else None):
                        step, outcome = await self._control(step, page_id, bool(save_macro))
                    if outcome:
                        cache.append((position, outcome))
                        if outcome == "healed" and step.target:
                            healed.append(step.target)
                if step.op != "wait":
                    await self.monitor.settle()
                await self._check_page()
                url, route, page_id = self._location()
                done.append(step)
                self._single_page()
            if save_macro and page_id:
                with db.write(self.conn):
                    nav.save_macro(self.conn, save_macro, page_id, done)
        except ValueError as exc:
            error = str(exc)
        except (BrowserTimeout, TimeoutError):
            if step.op in ("goto", "eval"):
                error = f"{step.op} timed out. Check readiness."
            else:
                root = "frame" if step.scope in self.view.frames else "subtree" if step.scope else "main page"
                if step.target in self.view.refs or ":" not in (step.target or ""):
                    root = "referenced or saved root"
                error = f"Locator timed out in {root}. Check frame, readiness, visibility and active filters."
        except (Error, TypeError) as exc:
            error = (
                "Invalid selector."
                if "selector" in str(exc).lower()
                else "Browser step failed. Take a new snapshot."
            )
        expired = self.monitor.expired or self.cfg.app.signing_in(self.page.url)
        if expired:
            error = self.expiry_hint
        url, route, _ = self._location()
        if (screenshot or error) and url and not expired:
            with suppress(Error, OSError, ValueError):
                fields = "input, textarea, [contenteditable], [autocomplete]"
                png = await self.page.screenshot(mask=[frame.locator(fields) for frame in self.page.frames])
                path = await asyncio.to_thread(_save_png, run_id, "fail" if error else "step", png)
            if not path and not error:
                error = "Cannot save the screenshot. Check the local run folder."
        if expired or self.page.is_closed():
            self.expired = expired
            await self.close()
        errors, counts = self.monitor.drain()
        if self.monitor.stopped and not expired:
            error = TAB_STOP
        return StepResult(
            ok=not error,
            steps_completed=len(done),
            current_url=url,
            matched_route=route,
            healed_locators=tuple(healed),
            errors_observed=errors,
            screenshot_path=path,
            auth_expired=expired,
            error=error,
            eval_results=tuple(values),
            evidence=counts,
            cache=tuple(cache),
        )
