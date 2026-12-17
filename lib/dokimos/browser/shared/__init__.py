"""Opt-in shared native-Linux browser lifecycle behind a narrow 6-symbol seam."""

from dokimos.browser.shared._protocol import Client as Client
from dokimos.browser.shared._protocol import Reply as Reply
from dokimos.browser.shared._protocol import Request as Request
from dokimos.browser.shared._protocol import control as control
from dokimos.browser.shared._registry import require_native as require_native


def bootstrap(lock: int, channel: int, build: str) -> int:
    from dokimos.browser.shared._owner import bootstrap as _bootstrap

    return _bootstrap(lock, channel, build)
