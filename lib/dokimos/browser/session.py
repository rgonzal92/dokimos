"""One persistent browser per MCP connection."""

import asyncio
import re
import sqlite3
import tempfile
from contextlib import suppress
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import msgspec
from cryptography.fernet import InvalidToken
from playwright.async_api import Browser, BrowserContext, Error, Playwright, async_playwright
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser import auth, locators
from dokimos.browser.monitors import Monitor
from dokimos.browser.snapshot import Snapshot
from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import MacroStep, StepResult
from dokimos.core.sanitize import fence, mask
from dokimos.store import db
from dokimos.store import navigation as nav
from dokimos.store.findings import normalize_route

LOGIN = "Run /dokimos:setup or 'dokimos auth login' and call browser_reset(reload_auth=true)."


class BrowserSession:
    def __init__(self, cfg: WorkspaceConfig, conn: sqlite3.Connection):
        self.cfg = cfg
        self.conn = conn
        self.pw: Playwright | None = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None

    async def close(self) -> None:
        try:
            if self.context:
                await self.context.close()
            if self.browser:
                await self.browser.close()
        finally:
            if self.pw:
                await self.pw.stop()
            self.context = self.browser = self.pw = None

    async def reset(self, reload_auth: bool = True) -> None:
        if self.context:
            await self.context.close()
            self.context = None
        state = auth.load_storage_state() if reload_auth else None
        if auth.auth_status(state) == "EXPIRED":
            raise ValueError(LOGIN)
        if not self.pw:
            self.pw = await async_playwright().start()
        if not self.browser or not self.browser.is_connected():
            self.browser = await auth.launch(self.pw, self.cfg, headless=self.cfg.browser.headless)
        context = await auth.new_context(self.browser, self.cfg, state)
        context.set_default_timeout(4000)
        context.set_default_navigation_timeout(30000)
        self.page = await context.new_page()
        self.view = Snapshot(self.page)
        self.monitor = Monitor(self.page, self.cfg.app)
        self.location: tuple[str, str | None, int] = ("", None, 0)
        self.context = context

    def _check_page(self) -> None:
        if self.monitor.expired or self.cfg.app.signing_in(self.page.url):
            raise ValueError(LOGIN)
        if self.page.url != "about:blank" and not self.cfg.app.allowed(self.page.url):
            raise ValueError("Outside configured application. Call browser_reset.")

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

    async def snapshot(self, scope: str | None = None, max_lines: int = 55, cursor: str | None = None) -> str:
        if not self.context:
            await self.reset()
        self._check_page()
        intents = [item.intent for item in nav.list_locators(self.conn, self._location()[2])]
        return await self.view.capture(intents, scope, max_lines, cursor)

    async def _control(self, step: MacroStep, page_id: int, saving: bool, healed: list[str]) -> MacroStep:
        target = step.target or ""
        cached = None
        if target not in self.view.refs and ":" not in target:
            cached = nav.get_locator(self.conn, page_id, target)
        counted = any(c.route == self.location[1] and c.intent == target for c in self.cfg.counted_controls)
        element, healing = await locators.resolve(self.view, step, cached, counted)
        ref = target in self.view.refs
        remember = (ref or step.save_as) and step.op in {"click", "fill", "select"}
        anchor = None
        if healing or (remember and page_id):
            anchor = await locators.anchors(self.view, element, page_id, step, healing)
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
            await element.fill(step.value)
        elif step.op == "select":
            await element.select_option(step.value)
        elif step.op == "press":
            await element.press(step.value)
        else:
            raise ValueError("Unknown operation.")
        if not (anchor or cached):
            return step
        with db.write(self.conn):
            if healing and anchor and cached and anchor != cached:
                nav.record_heal(
                    self.conn, anchor, a11y_regressed=bool(cached.aria_name and not anchor.aria_name)
                )
                healed.append(cached.intent)
            elif anchor and not healing:
                nav.upsert_locator(self.conn, anchor)
            if cached:
                nav.record_hit(self.conn, page_id, target)
        return msgspec.structs.replace(step, target=anchor.intent, save_as=None) if anchor else step

    async def _screenshot(self, run_id: str, failed: bool) -> str:
        runs = Path(".dokimos/runs")
        folder = runs / run_id
        for directory in (runs, folder):
            directory.mkdir(mode=0o700, exist_ok=True)
            if directory.is_symlink():
                raise ValueError("Unsafe screenshot folder.")
        fields = "input, textarea, [contenteditable], [autocomplete]"
        png = await self.page.screenshot(mask=[frame.locator(fields) for frame in self.page.frames])
        prefix = "fail" if failed else "step"
        with tempfile.NamedTemporaryFile(
            dir=folder, prefix=f"{prefix}-{db.now_ms()}-", suffix=".png", delete=False
        ) as stream:
            stream.write(png)
            return str(folder / Path(stream.name).name)

    async def act(
        self,
        steps: list[MacroStep],
        run_id: str = "local",
        screenshot: bool = False,
        save_macro: str | None = None,
    ) -> StepResult:
        if not 1 <= len(steps) <= 20 or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,79}", run_id):
            raise ValueError("Use 1 to 20 steps and a simple run ID.")
        if save_macro is not None:
            data = msgspec.json.encode((save_macro, steps)).decode()
            unsafe = any(
                s.op == "eval" or (s.op == "goto" and re.search(r"[?#]", s.target or "")) for s in steps
            )
            if not save_macro.strip() or mask(data) != data or unsafe:
                raise ValueError("Use a macro name and omit scripts and sensitive values.")
        if not self.context:
            try:
                await self.reset()
            except (InvalidToken, ValueError, OSError):
                return StepResult(False, 0, "", auth_expired=True, error=LOGIN)

        self.view.cursor = None
        done: list[MacroStep] = []
        healed: list[str] = []
        results: list[str] = []
        error = path = None
        url, route, page_id = self._location()
        try:
            for step in steps:
                self._check_page()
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
                    results.append(fence(msgspec.json.encode(result).decode(), 10, 1000))
                elif step.op == "press" and not step.target and step.value:
                    await self.page.keyboard.press(step.value)
                else:
                    async with asyncio.timeout(4 if step.op == "wait" else None):
                        step = await self._control(step, page_id, bool(save_macro), healed)
                if step.op != "wait":
                    await self.monitor.settle()
                self._check_page()
                url, route, page_id = self._location()
                done.append(step)
            if save_macro and page_id:
                with db.write(self.conn):
                    nav.save_macro(self.conn, save_macro, page_id, done)
        except ValueError as exc:
            error = str(exc)
        except (BrowserTimeout, TimeoutError):
            error = "Browser step timed out. Check visibility."
        except (Error, TypeError) as exc:
            error = (
                "Invalid selector."
                if "selector" in str(exc).lower()
                else "Browser step failed. Take a new snapshot."
            )
        expired = self.monitor.expired or self.cfg.app.signing_in(self.page.url)
        if expired:
            error = LOGIN
        url, route, _ = self._location()
        if (screenshot or error) and url and not expired:
            with suppress(Error, OSError, ValueError):
                path = await self._screenshot(run_id, bool(error))
            if not path and not error:
                error = "Cannot save the screenshot. Check the local run folder."
        details, evidence = self.monitor.drain()
        return StepResult(
            not error,
            len(done),
            url,
            route,
            tuple(healed),
            details,
            path,
            expired,
            error,
            tuple(results),
            evidence,
        )
