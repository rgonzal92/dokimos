"""Decide whether one page may still be used, including after sign-in expiry or an HTTP 401."""

import asyncio
from collections.abc import Callable

from playwright.async_api import Error, Page

from dokimos.browser import auth
from dokimos.browser.monitors import Monitor
from dokimos.core.config import App

UNVERIFIED_401 = "Sign-in verification inconclusive. Check sign-in and reset before continuing. Never replay."
LOCAL_401 = "HTTP 401 interrupted the action. Sign-in verified. Never replay."
SAVED_EXPIRY = "Saved sign-in unverified. Check auth status --live."
TAB_STOP = (
    "Popup request or extra page detected. Browser actions stopped. Document unverified. "
    "An approved reset closes all managed tabs. Never replay."
)
OUTSIDE = "Outside configured application. Call browser_reset."


class PageHealth:
    def __init__(
        self,
        page: Page,
        app: App,
        monitor: Monitor,
        clear_view: Callable[[], None],
        expiry_hint: str,
        reset_hint: str | None,
    ) -> None:
        self._page, self._app, self._monitor, self._clear_view = page, app, monitor, clear_view
        self.expiry_hint, self._reset_hint = expiry_hint, reset_hint
        self.expired = self._unverified = self._sticky_reset = False

    @property
    def clean(self) -> bool:
        return not (self._monitor.expired or self._monitor.unauthorized or self._monitor.stopped)

    @property
    def unverified(self) -> bool:
        return self._unverified

    def error(self, *, check_url: bool = True, check_tab: bool = True) -> str | None:
        """Return why the page must not be used, and forget its refs unless it is only outside the app."""
        if not self.expired and (self._monitor.expired or self._app.sign_in_url(self._page.url)):
            self.expired = True
            self.expiry_hint += f" First signal: {self._monitor.expire('login page')}. Never replay."
        if self.expired:
            reason: str | None = self.expiry_hint
        elif self._unverified:
            reason = UNVERIFIED_401
        elif check_tab and self._monitor.stopped:
            reason = TAB_STOP
        else:
            reason = (
                self._address_error() if check_url or self._reset_hint or self._page.is_closed() else None
            )
        if reason and reason != OUTSIDE:
            self._clear_view()
        return reason

    def _address_error(self) -> str | None:
        closed, url = self._page.is_closed(), self._page.url
        if closed or (url != "about:blank" and not self._app.allowed(url)):
            self._sticky_reset = bool(self._reset_hint)
            return self._reset_hint or ("Window closed. Call browser_reset." if closed else OUTSIDE)
        return self._reset_hint if self._sticky_reset else None

    def usable(self, *, check_tab: bool = True) -> bool:
        return not self._monitor.unauthorized and not self.error(check_tab=check_tab)

    def require(self, *, check_tab: bool = True) -> None:
        reason = self.error(check_tab=check_tab)
        if reason or self._monitor.unauthorized:
            raise ValueError(reason or LOCAL_401)

    async def resolve_401(self) -> str | None:
        """Check a held 401 in its own tab. Return a stop reason even when sign-in is still valid."""
        if (
            not self._monitor.unauthorized
            or self.expired
            or self._monitor.expired
            or self._unverified
            or self._page.is_closed()
        ):
            return None
        try:
            async with asyncio.timeout(35):
                tab = await self._monitor.verification_tab()
                try:
                    status = await auth.verify_page(tab, self._app)
                finally:
                    await tab.close()
        except (Error, ValueError, TimeoutError):
            status = ""
        self._monitor.resolve_401(expired=status == "EXPIRED")
        self._unverified = status not in ("EXPIRED", "VALID")
        return self.error(check_url=False) or LOCAL_401

    async def resolved_error(self, *, check_url: bool = True) -> str | None:
        return await self.resolve_401() or self.error(check_url=check_url)
