"""Write the user's answers into the cases that wait for them."""

import msgspec

from dokimos.core import SettingsError
from dokimos.core.plan._done import restamped
from dokimos.core.plan._model import CoverageLedger, PlannedCase, Record, cleaned, settle
from dokimos.core.report import Intent


class Confirmation(Record, frozen=True):
    """What the user said about one case. `source` quotes the answer."""

    id: str
    source: str
    expected: str = ""
    intent: Intent | None = None


def _confirmed(case: PlannedCase, answer: Confirmation, label: str) -> PlannedCase:
    if not answer.source or not (answer.expected or answer.intent):
        raise SettingsError(f"Supply the user's answer as source with an expected or intent in {label}.")
    changed = ""
    if answer.expected and case.status != "UNCONFIRMED":
        changed = "expected"
    elif answer.intent and case.intent not in ("UNCONFIRMED", answer.intent):
        changed = "intent"
    if changed:
        raise SettingsError(f"{label}.{changed} changes a value that is not UNCONFIRMED. Nothing was saved.")
    if answer.intent and case.intent == "UNCONFIRMED":
        case = msgspec.structs.replace(case, intent=answer.intent, intent_basis=answer.source)
    if not answer.expected:
        return case
    source = f"User confirmed: {answer.source}"
    case = msgspec.structs.replace(
        case, expected=answer.expected, infer=False, source=source, status="PLANNED"
    )
    case.check_planned(label)
    return case


def apply_confirm(ledger: CoverageLedger, confirmations: tuple[Confirmation, ...]) -> CoverageLedger:
    """Change only UNCONFIRMED expectations and goals. A goal alone never confirms the expected result."""
    answers = [cleaned(answer) for answer in confirmations]
    known = {case.id: case for case in ledger.cases}
    if not answers or len({answer.id for answer in answers}) != len(answers):
        raise SettingsError("Confirm one or more cases, each once.")
    for i, answer in enumerate(answers):
        if answer.id not in known:
            raise SettingsError(f"confirmations[{i}].id is not a case in this plan. Nothing was saved.")
        known[answer.id] = _confirmed(known[answer.id], answer, f"confirmations[{i}]")
    return restamped(ledger, settle(ledger, tuple(known.values())))
