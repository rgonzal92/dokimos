"""Opt-in shared native-Linux browser lifecycle. Its seams are the protocol, registry and owner modules."""

from dokimos.browser.auth import require_native as require_native
from dokimos.browser.shared.protocol import Client as Client
from dokimos.browser.shared.protocol import Reply as Reply
from dokimos.browser.shared.protocol import Request as Request
from dokimos.browser.shared.protocol import control as control


def bootstrap(lock: int, channel: int, build: str) -> int:
    from dokimos.browser.shared.owner import bootstrap as _bootstrap

    return _bootstrap(lock, channel, build)
