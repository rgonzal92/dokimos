"""Match Ticket + Code citations against current evidence in ledger order."""

import re
from collections.abc import Callable

from dokimos.core.config import SourceLine
from dokimos.core.plan._model import CoverageLedger


def _matches(expected: str, mapped: str) -> bool:
    text = expected.lower().rstrip(".")
    if text == mapped.lower():
        return True
    limit = re.fullmatch(r"(\w+) (max|min) (\d+)", mapped.lower())
    if not limit:
        return False
    field, kind, number = limit.groups()
    phrase = "at most" if kind == "max" else "at least"
    return bool(re.fullmatch(rf"(?:choose|select|allow|show) {phrase} {number} {field}", text))


def _related(expected: str, code: str) -> bool:
    claim = re.fullmatch(r"(?:display|show) (?:the )?([\w -]+)\.?", expected, re.I)
    if not claim or re.search(
        r"\b(no|not|never|hide|hidden|disabled|without|least|most|minimum|maximum)\b", expected, re.I
    ):
        return False
    label = re.fullmatch(
        r"(?:return )?(?:<main>)?<(h[1-6]|p|span|div|label)>([\w -]+)</\1>(?:</main>)?", code
    )
    return bool(label and label[2].casefold() == claim[1].casefold())


def match_evidence(
    ledger: CoverageLedger,
    fresh: CoverageLedger,
    lines: dict[str, str],
    verified: Callable[[SourceLine, str], bool],
) -> dict[str, tuple[str, str]]:
    current = {row.id: row for row in fresh.obligations}
    found = {}
    for case in ledger.cases:
        if not case.can_infer() or case.protected or case.expected not in lines:
            continue
        rows = [r for r in ledger.obligations if r.id in case.obligation_ids]
        if [r.text for r in rows if r.origin == "jira"] != [case.expected]:
            continue
        if case.code:
            if len(rows) != 1 or not _related(case.expected, case.code.text):
                continue
            site = next((p.component for p in fresh.pages if case.pages == (p.route,)), "")
            if not verified(case.code, site):
                continue
            citation = f"{case.code.file}:{case.code.line} · {case.code.text}"
        else:
            row = next((r for r in rows if r.origin == "map"), None)
            now = current.get(row.id) if row else None
            if not (
                row
                and len(rows) == 2
                and now
                and now.kind in ("rule", "condition", "display", "prerequisite")
                and now.source
                and now.digest
                and now.digest == row.digest
                and now.text == row.text
                and case.pages == (now.page,)
                and _matches(case.expected, now.text)
            ):
                continue
            citation = f"{now.source} · {now.text} ({now.digest})"
        found[case.id] = (case.expected, f"Ticket + Code · {lines[case.expected]} · {citation}")
    return found
