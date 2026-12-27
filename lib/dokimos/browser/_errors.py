"""Say why a browser step stopped, without loading Playwright."""

from dokimos.core.models import MacroStep
from dokimos.core.report import AttemptFailure


class AttemptStop(ValueError):
    failure: AttemptFailure


class UnsafeSession(AttemptStop):
    failure = AttemptFailure.SAFETY


class Unavailable(AttemptStop):
    failure = AttemptFailure.PREREQUISITE


class WaitTimeout(AttemptStop):
    failure = AttemptFailure.WAIT_TIMEOUT

    def __init__(self, reason: str, step: MacroStep | None = None) -> None:
        super().__init__(reason)
        self.step = step


class Cropped(AttemptStop):
    failure = AttemptFailure.CROPPED

    def __init__(self) -> None:
        super().__init__("Checkpoint cropped or obscured. For cells, check the row. Never replay.")


class Refused(AttemptStop):
    """A step stopped before dispatch. As the first step it leaves the record unlocked."""

    failure = AttemptFailure.PREFLIGHT


class CheckFailed(ValueError):
    pass


class PageError(Exception):
    """The browser could not do what a step asked."""


class PageTimeout(PageError, TimeoutError):
    pass
