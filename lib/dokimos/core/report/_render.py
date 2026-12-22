from collections.abc import Callable

import msgspec

from dokimos.core.report import _resolutions
from dokimos.core.report._env import ReportEnv
from dokimos.core.report._events import (
    Assessment,
    Batch,
    Began,
    Case,
    Decision,
    Event,
    Fault,
    Observation,
    Review,
    Rollout,
    Start,
)
from dokimos.core.report._grading import (
    BACKGROUND,
    INCOMPLETE,
    CaseOutcome,
    Grading,
    case_id,
    needs_review,
    outcome,
    resolved_activity,
    revision_label,
)
from dokimos.core.report._preparation import cleanup
from dokimos.core.sanitize import fence

LIMIT = 65536
MAX_RUN = 4 * 1024 * 1024
IMMEDIATE_RECOVERY = {"preflight"}
READ_RECOVERY = {
    "auth_navigation",
    "read_interrupted",
    "auth_read",
    "wait_timeout",
    "cropped",
    "partial_check_failed",
}
RECOVERABLE = IMMEDIATE_RECOVERY | READ_RECOVERY


def uncertain(events: list[Event]) -> list[Began]:
    safe = {None, *RECOVERABLE}
    completed = {
        e.began.binding.batch
        for e in events
        if isinstance(e, Observation)
        and (
            e.error in safe
            or e.error == "check_failed"
            and e.completed + 1 == len(e.began.ops)
            or e.error in ("prerequisite", "safety")
            and not set(e.began.ops[: e.completed]) - {"check"}
        )
    }
    return [e for e in events if isinstance(e, Began) and e.binding.batch not in completed]


def same_attempt(a: Batch | Decision | Assessment, b: Batch | Decision | Fault | Assessment) -> bool:
    return a.case == b.case and a.attempt == b.attempt


def gaps(start: Start, events: list[Event], resolved: set[str] | None = None) -> list[str]:
    pending: dict[str, None] = {}
    explained = {(e.case, e.attempt) for e in events if isinstance(e, Assessment) and e.explanation.strip()}
    for entry, e in enumerate(events, 1):
        if isinstance(e, Review):
            if any(e.counts.values()) and not e.evidence.strip():
                pending[f"Unexplained reset activity at entry {entry}"] = None
        elif isinstance(e, Observation):
            b = e.began.binding
            for kind in sorted(e.activity()):
                if (
                    start.scoped
                    or needs_review(kind)
                    or kind in INCOMPLETE
                    or (b.case, b.attempt) not in explained
                ):
                    pending[f"{kind} in {b.batch}"] = None
    for item in resolved_activity(events) if resolved is None else resolved:
        pending.pop(item, None)
    opening = _resolutions.items(start)
    state = _resolutions.states(opening, events)
    return [text for key, text in opening.items() if state[key] <= 0] + list(pending)


def classify(start: Start, events: list[Event], resolved: set[str]) -> tuple[list[str], list[str]]:
    pending = gaps(start, events, resolved)
    if not start.scoped:
        return pending, []
    latest = {}
    setup = set()
    for e in events:
        if isinstance(e, Decision) and e.rule not in ("Preparation", "Prerequisite"):
            latest[e.case] = e.attempt
        elif isinstance(e, Decision):
            setup.add((e.case, e.attempt))
    incidental = set()
    for obs in events:
        if isinstance(obs, Observation):
            b = obs.began.binding
            for kind in obs.activity():
                if kind in BACKGROUND or (
                    (b.case, b.attempt) not in setup
                    and b.attempt < latest.get(b.case, 0)
                    and not b.graphql_required
                    and not obs.error
                ):
                    incidental.add(f"{kind} in {b.batch}")
    incidental.difference_update(start.questions + start.gaps)
    return [x for x in pending if x not in incidental], [x for x in pending if x in incidental]


def block_reason(related: list[Event], image_bytes: Callable[[str], int]) -> str:
    decision = next((e for e in reversed(related) if isinstance(e, Decision)), None)
    if not decision:
        return "Missing decision or unattempted case."
    proof = [o for o in related if isinstance(o, Observation) and same_attempt(decision, o.began.binding)]
    if len({o.began.binding.record for o in proof}) > 1:
        return "Conflicting record aliases in batches " + ", ".join(o.began.binding.batch for o in proof)
    for o in proof:
        if o.error:
            return f"Batch {o.began.binding.batch} stopped ({o.error}). See skills/run/recovery.md."
        if o.screenshot and not image_bytes(o.screenshot):
            return "Screenshot unavailable for " + o.began.binding.batch
    if not proof or not proof[-1].screenshot:
        return "Missing observation or decisive screenshot."
    if any(o.activity() for o in proof):
        return "Verify activity and required requests for this attempt."
    return "Incomplete or inconclusive assessment. Verify conditions, record, revision and deployment."


def summary(start: Start, results: dict[str, str], uncovered: list[str], pending: list[str]) -> str:
    values = list(results.values())
    status = "FAIL" if "FAIL" in values else "BLOCKED" if "BLOCKED" in values else "PASS"
    if status == "PASS" and (pending or start.command == "test" and (uncovered or not start.criteria)):
        status = "BLOCKED"
    if start.command == "bug-hunt":
        return (
            "Hunt Result "
            + {
                "FAIL": "Confirmed defects found",
                "BLOCKED": "Exploration blocked",
                "PASS": "No confirmed defects found",
            }[status]
        )
    if start.command == "run":
        return f"Execution Scope {status} · Ticket Not reassessed"
    return f"Ticket verdict {status}"


def scope_text(
    start: Start, pending: list[str], scope: dict[str, dict[str, list[str]]], actions: list[str]
) -> str:
    data = {
        "Exclusions": start.exclusions,
        "Advisories": {
            f"{key} {kind}": start.gaps[int(key[1:]) - 1] for key, kind in start.advisories.items()
        },
        "Questions and Gaps": pending,
        "Next actions": actions,
        **scope,
    }
    return fence(msgspec.json.encode({k: v for k, v in data.items() if v}).decode(), LIMIT, MAX_RUN)


def uncovered_items(scope: dict[str, dict[str, list[str]]], results: dict[str, str]) -> list[str]:
    covered = {key for key, status in results.items() if status in ("PASS", "FAIL")}
    return [
        item + " uncovered"
        for group in scope.values()
        for item, ids in group.items()
        if covered.isdisjoint(ids)
    ]


def revisions(events: list[Event]) -> tuple[str, str]:
    latest = {e.binding.case: e.binding for e in events if isinstance(e, Began)}
    missing = [key for key, b in latest.items() if b.revision_source == "unknown"]
    labels = dict.fromkeys(revision_label(b) for b in latest.values())
    return ", ".join(labels) or "unrecorded", (
        "Application revision unknown for " + ", ".join(missing) if missing else ""
    )


def render(events: list[Event], env: ReportEnv, interrupted: bool = False) -> str:
    start = events[0]
    if not isinstance(start, Start):
        raise ValueError
    reading = Grading(start, events, env)
    graded = {
        c.id: CaseOutcome("BLOCKED") if interrupted else outcome(c, reading)
        for c in start.cases
        if c.id in start.selected
    }
    results = {key: result.verdict for key, result in graded.items()}
    findings: dict[str, list[str]] = {}
    for key, result in graded.items():
        if result.finding:
            findings.setdefault(result.finding, []).append(key)
    scope = start.scope()
    uncovered = uncovered_items(scope, results)
    pending, notes = classify(start, events, reading.resolved)
    actions = _resolutions.next_steps(start, events, uncovered, results)
    builds, missing = revisions(events)
    lines = [
        f"# /dokimos:{start.command}",
        fence(start.ticket) if start.ticket else "",
        summary(start, results, uncovered, pending) + " · Application " + builds,
        missing,
        *(f"Entry {i}\n{display(e)}" for i, e in enumerate(events, 1) if isinstance(e, (Review, Rollout))),
        " · ".join(f"{s} {list(results.values()).count(s)}" for s in ("PASS", "FAIL", "BLOCKED")),
        *(line for result in graded.values() for line in result.history),
        *(["Observations", fence("\n".join(notes), LIMIT, MAX_RUN)] if notes else []),
        *cleanup(reading.changes),
        *(f"Finding {key} · {', '.join(cases)}" for key, cases in findings.items()),
        *(
            fence(f"Exclusion {e.case} {e.finding} · {e.exclusion}", LIMIT, LIMIT)
            for e in events
            if isinstance(e, Assessment) and e.relevance == "unrelated"
        ),
        scope_text(start, pending + uncovered, scope, actions),
    ]
    lines.extend(evidence(start, results, events, reading.image_bytes))
    return "\n\n".join(lines)


def display(e: Event | Case) -> str:
    if isinstance(e, Observation) and e.diagnostics:
        row = e.diagnostics[0]
        summary = (
            f"{len(e.diagnostics)} diagnostics in report.jsonl · batch {e.began.binding.batch} "
            f"· {row['kind']} {row.get('reason', row.get('type', ''))}"
        )
        return fence(
            msgspec.json.encode(msgspec.structs.replace(e, diagnostics=())).decode() + "\n" + summary,
            LIMIT,
            LIMIT,
        )
    return fence(msgspec.json.encode(e).decode(), LIMIT, LIMIT)


def evidence(
    start: Start, results: dict[str, str], events: list[Event], image_bytes: Callable[[str], int]
) -> list[str]:
    by_case: dict[str, list[Event]] = {}
    pending: dict[str, list[Began]] = {}
    for event in events:
        if (key := case_id(event)) is not None:
            by_case.setdefault(key, []).append(event)
    for action in uncertain(events):
        pending.setdefault(action.binding.case, []).append(action)
    lines = []
    for case in start.cases:
        status = results.get(case.id, "Not rerun")
        lines.extend(
            case_evidence(case, status, by_case.get(case.id, []), pending.get(case.id, []), image_bytes)
        )
    return lines


def case_evidence(
    case: Case, status: str, related: list[Event], pending: list[Began], image_bytes: Callable[[str], int]
) -> list[str]:
    checked = [o for o in related if isinstance(o, Observation)]
    images = [image_bytes(o.screenshot) for o in checked if o.screenshot]
    images.extend(image_bytes(o.last_clean[1]) for o in checked if o.last_clean)
    cost = f"{sum(o.duration_ms for o in checked)} ms · {len(images)} captures · {sum(images)} bytes"
    build = revision_label(checked[-1].began.binding) if checked else "unrecorded"
    lines = [
        f"## {case.id} {status} {case.intent} · Application {build}",
        f"Case Evidence · {cost}",
        display(case),
    ]
    if status == "BLOCKED":
        lines.append(block_reason(related, image_bytes))
    lines.extend(display(e) for e in related if not isinstance(e, Batch))
    lines.extend(
        f"Uncertain action on {x.binding.record}. Never replay. Batch {x.binding.batch}. Verify effects."
        for x in pending
    )
    return lines
