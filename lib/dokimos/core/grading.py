import stat
from itertools import groupby
from pathlib import Path

from dokimos.core._preparation import settings_current
from dokimos.core.files import safe_file
from dokimos.core.run_events import (
    UNKNOWN_REVISIONS,
    Assessment,
    Batch,
    Began,
    Case,
    Confirmation,
    Decision,
    Event,
    Observation,
    Review,
    Start,
)

READ_ONLY = {"goto", "wait", "check", "scroll", "field_state"}
INCOMPLETE = {"graphql_incomplete", "frame_load_incomplete"}


def for_case(events: list[Event], case: str) -> list[Event]:
    return [
        e
        for e in events
        if not isinstance(e, (Start, Began, Review))
        and (e.began.binding.case if isinstance(e, Observation) else e.case) == case
    ]


def needs_review(kind: str) -> bool:
    return kind in ("console", "page") or kind.startswith("unassigned_")


def complete(o: Observation, a: Assessment) -> bool:
    counts = o.counts or {}
    required = {"console", "page", "http", "graphql_checked", "graphql_errors", "graphql_incomplete"}
    if o.began.binding.revision.lower() in UNKNOWN_REVISIONS:
        return False
    kinds = o.activity()
    if not required <= counts.keys() or o.duration_ms < 0 or INCOMPLETE & kinds:
        return False
    if not a.explanation.strip() and not all(map(needs_review, kinds)):
        return False
    if o.error == "check_failed" and a.conclusion == "contradiction":
        return o.completed == len(o.began.ops) - 1 and o.began.ops[-1] == "check"
    return not o.error and o.completed == len(o.began.ops)


def image_bytes(filename: str) -> int:
    try:
        image = Path(filename).lstat()
    except OSError:
        return 0
    return image.st_size if safe_file(image) and stat.S_ISREG(image.st_mode) else 0


def grade(start: Start, case: Case, d: Decision, proof: list[Observation], a: Assessment) -> str:
    if d.rule == "Prerequisite" or (case.intent == "UNCONFIRMED" and not d.confirmed_intent):
        return "BLOCKED"
    if not proof or not a.supports(case, d, proof) or (case.protected and not d.live):
        return "BLOCKED"
    first, last = proof[0], proof[-1]
    if case.transition and (
        not first.screenshot
        or first.screenshot == last.screenshot
        or not first.began.ops
        or set(first.began.ops) - {"check", "wait"}
    ):
        return "BLOCKED"
    if d.rule == "Suggestion" and a.confirmation != Confirmation(
        last.began.binding.revision, d.checkpoint, d.conditions, d.expected, last.began.binding.build
    ):
        return "BLOCKED"
    if not last.screenshot or not all(complete(o, a) for o in proof):
        return "BLOCKED"
    for ops, repeats in groupby(proof, key=lambda o: o.began.ops):
        checks = list(repeats)
        if ops == ["check"] and len(checks) > 1 and not (checks[0].screenshot and checks[-1].screenshot):
            return "BLOCKED"
    if any(
        ((case.transition or a.require_same_record) and o.began.binding.record != last.began.binding.record)
        or o.began.binding.revision != last.began.binding.revision
        or o.began.binding.build != last.began.binding.build
        or (d.live and (not o.live_checked or not o.began.binding.bound(d.live)))
        or (d.requires_deployment(start, case) and not d.deployed(start, o.began.binding, o.began.at))
        or (o.screenshot and not image_bytes(o.screenshot))
        for o in proof
    ):
        return "BLOCKED"
    if a.relevance == "unknown" or (a.relevance == "unrelated" and a.conclusion == "contradiction"):
        return "BLOCKED"
    return "FAIL" if a.conclusion == "contradiction" else "PASS"


def outcome(
    start: Start, case: Case, events: list[Event], findings: dict[str, list[str]], revision: str
) -> str:
    failures: dict[str, str] = {}
    verdict = "BLOCKED"
    decision = None
    proof: list[Observation] = []
    issued = 0
    for e in for_case(events, case.id):
        if isinstance(e, Decision):
            decision, proof, issued = e, [], 0
            verdict = "BLOCKED"
        elif isinstance(e, Batch):
            issued += 1
        elif isinstance(e, Observation):
            proof.append(e)
        elif isinstance(e, Assessment) and decision and len(proof) == issued:
            verdict = grade(start, case, decision, proof, e)
            if verdict == "PASS" and not settings_current(
                events, case, proof[-1].began.binding, decision.live
            ):
                verdict = "BLOCKED"
            observed = proof[-1].began.binding.revision
            if verdict == "FAIL":
                failures.setdefault(observed, e.finding or f"for {case.id}")
            if observed != revision or (failures and not decision.deployment_fix.strip()):
                verdict = "BLOCKED"
    if revision in failures:
        findings.setdefault(failures[revision], []).append(case.id)
        return "FAIL"
    return verdict
