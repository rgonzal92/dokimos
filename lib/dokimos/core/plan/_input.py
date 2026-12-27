"""Decode the records a caller may add to a Test Plan, except the fields only Dokimos may fill."""

from dokimos.core import SettingsError
from dokimos.core.plan._confirm import Confirmation
from dokimos.core.plan._model import PlannedCase
from dokimos.core.plan._save import PlanUpdate
from dokimos.core.records import SUPPLIED, Supplied, decode, load

_LIMIT = 1024 * 1024
_SUPPLIED: Supplied = {PlannedCase: dict.fromkeys(("deferred", "after_runs", "edited"), SUPPLIED)}


def _decode[T](record: str, model: type[T]) -> T:
    try:
        return decode(load(record, _LIMIT), model, _SUPPLIED)
    except SettingsError as exc:
        raise SettingsError(f"{exc} See skills/run/ledger.md.") from None


def decode_update(record: str) -> PlanUpdate:
    return _decode(record, PlanUpdate)


def decode_confirmations(record: str) -> tuple[Confirmation, ...]:
    return _decode(record, tuple[Confirmation, ...])
