"""Present a graded run as text. Only `read_report` uses this module."""

import re
from collections.abc import Callable, Iterable, Iterator

import msgspec

from dokimos.core.files import MAX_RUN
from dokimos.core.report._artifacts import RAW_CONSOLE_FILE
from dokimos.core.report._correction import describe
from dokimos.core.report._deployment import UNRECORDED, revision_gaps
from dokimos.core.report._env import BACKGROUND, LIMIT, ReportEnv, run_of
from dokimos.core.report._events import (
    Assessment,
    Batch,
    Began,
    Case,
    Decision,
    Event,
    Observation,
    RefreshJira,
    Review,
    Rollout,
    Start,
)
from dokimos.core.report._grading import CaseOutcome, Grading, missing_image, revision_label
from dokimos.core.report._state import SETUP, Change, RunState, attempt_of, case_id
from dokimos.core.sanitize import fence

_APPROVE_NOTICE = (
    """sh -c 'umask 077 && cd -P "$HOME" && [ "$PWD" = "$HOME" ] || exit 1; """
    "for d in .local .local/share .local/share/dokimos; do "
    """[ ! -L "$d" ] && mkdir -p "$d" || exit 1; done; """
    """u="$(id -un)" && [ -n "$(find "$d" -prune -type d -user "$u" -perm 700)" ] || exit 1; """
    """f="$d/console.allow"; [ ! -L "$f" ] || exit 1; """
    """[ -e "$f" ] || (set -C; : > "$f") || exit 1; """
    """[ -n "$(find "$f" -prune -type f -user "$u" -perm 600 -links 1)" ] && """
    """printf "%s\\n" {} >> "$f"'"""
)


def classify(state: RunState) -> tuple[list[str], list[str]]:
    """Separate what still blocks the run from activity that belongs to no current check."""
    start = state.start
    pending = [text for key, text in state.opening.items() if state.answered[key] <= 0]
    pending += state.open_activity()
    if not start.scoped:
        return pending, []
    latest = {d.case: d.attempt for d in state.decisions.values() if d.rule not in SETUP}
    incidental = set[str]()
    for obs in state.observations:
        b = obs.began.binding
        superseded = (
            state.decisions[attempt_of(b)].rule not in SETUP
            and b.attempt < latest.get(b.case, 0)
            and not b.graphql_required
            and not obs.error
        )
        incidental.update(
            f"{kind} in {b.batch}" for kind in obs.activity() if kind in BACKGROUND or superseded
        )
    incidental.difference_update(start.questions + start.gaps)
    return [x for x in pending if x not in incidental], [x for x in pending if x in incidental]


def cleanup_lines(history: Iterable[Change]) -> list[str]:
    work = {}
    for batch, live, verified in history:
        change = live.prepare
        if not change:
            continue
        if change.restore and verified:
            status = "Verified cleanup"
        elif not verified or change.cleanup != "none":
            status = "Outstanding cleanup"
        else:
            status = "Verified preparation"
        work[batch.record] = f"{status} for {batch.record} · {batch.batch}"
    return list(work.values())


def next_steps(state: RunState, uncovered: list[str], results: dict[str, str]) -> list[str]:
    start = state.start
    pending = []
    batches = {a.case: a.batch for a in state.claims.values()}
    for key, position in state.answered.items():
        if position > 0:
            continue
        case = start.observations.get(key) or start.requirements.get(key)
        label = f"{key} ({case})" if case else key
        if position < 0:
            label += f" after {-position}"
        elif case and key in start.observations and results.get(case) == "PASS":
            label += f" verify observation against {batches[case]}"
        pending.append(label)
    steps = []
    if pending:
        steps.append("Open items in order " + ", ".join(pending))
        if not start.actions:
            steps.append("Check cited evidence within scope. Ask once for missing user decisions.")
    if uncovered and start.command == "test":
        steps.append("Check uncovered criteria and pages against the linked cases. Never replay actions.")
    return start.actions + steps


def block_reason(related: list[Event], image_bytes: Callable[[str], int]) -> str:
    decision = next((e for e in reversed(related) if isinstance(e, Decision)), None)
    if not decision:
        return "Missing decision or unattempted case."
    proof = [
        o
        for o in related
        if isinstance(o, Observation) and attempt_of(o.began.binding) == attempt_of(decision)
    ]
    if len({o.began.binding.record for o in proof}) > 1:
        return "Conflicting record aliases in batches " + ", ".join(o.began.binding.batch for o in proof)
    for o in proof:
        if o.error:
            return f"Batch {o.began.binding.batch} stopped ({o.error}). See skills/run/recovery.md."
        if missing_image(o, image_bytes):
            return "Screenshot unavailable for " + o.began.binding.batch
    if not proof or not proof[-1].screenshot:
        return "Missing observation or decisive screenshot."
    if any(o.activity() for o in proof):
        return "Verify activity and required requests for this attempt."
    return "Incomplete or inconclusive assessment. Verify conditions, record, revision and deployment."


def summary(start: Start, results: dict[str, str], uncovered: list[str], pending: list[str]) -> str:
    causes = []
    if pending:
        count = len(pending)
        causes.append(f"{count} open {'gap' if count == 1 else 'gaps'}")
    if start.command == "test":
        if uncovered:
            causes.append(f"{len(uncovered)} uncovered")
        if not start.criteria:
            causes.append("no criteria")
    values = results.values()
    status = "FAIL" if "FAIL" in values else "BLOCKED" if "BLOCKED" in values or causes else "PASS"
    detail = " · " + ", ".join(causes) if status == "BLOCKED" and causes else ""
    if start.command == "bug-hunt":
        label = {
            "FAIL": "Confirmed defects found",
            "BLOCKED": "Exploration blocked",
            "PASS": "No confirmed defects found",
        }[status]
        return f"Hunt Result {label}{detail}"
    if start.command == "run":
        return f"Execution Scope {status} · Ticket Not reassessed{detail}"
    if status == "PASS" and (count := len(start.outside_browser)):
        detail = f" · {count} outside-browser {'check' if count == 1 else 'checks'} remaining"
    return f"Ticket verdict {status}{detail}"


def scope_text(
    start: Start,
    pending: list[str],
    scope: dict[str, dict[str, list[str]]],
    actions: list[str],
    deployment_gaps: list[str],
) -> str:
    data = {
        "Exclusions": start.exclusions,
        "Outside-Browser Checks": start.outside_browser,
        "Advisories": {
            f"{key} {kind}": start.gaps[int(key[1:]) - 1] for key, kind in start.advisories.items()
        },
        "Questions and Gaps": pending,
        "Deployment Gaps": deployment_gaps,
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


def revisions(state: RunState) -> tuple[str, str, list[str]]:
    start, events = state.start, state.events
    unknown = state.rollouts[-1].unrecorded if state.rollouts else start.unrecorded
    gaps = revision_gaps(unknown)
    if any(isinstance(e, Began) and e.binding.revision_unconfigured for e in events):
        gaps.append(f"{UNRECORDED}. No version source configured.")
    latest = {e.binding.case: e.binding for e in events if isinstance(e, Began)}
    missing = [
        key for key, b in latest.items() if b.revision_source == "unknown" and not b.revision_unconfigured
    ]
    labels = dict.fromkeys(revision_label(b, start) for b in latest.values())
    label = UNRECORDED if start.unrecorded else "Application revision unknown"
    warning = f"{label} for " + ", ".join(missing) if missing else ""
    return ", ".join(labels) or "unrecorded", warning, gaps


def startup_notices(state: RunState) -> list[str]:
    lines: list[str] = []
    shown: set[tuple[object, str]] = set()
    for observation in state.observations:
        if observation.began.ops[:1] != ["goto"]:
            continue
        batch = observation.began.binding.batch
        approved = (observation.counts or {}).get("approved_notice", 0)
        if approved > 0:
            noun = "notice" if approved == 1 else "notices"
            lines.append(f"Note: {approved} approved startup {noun} in {batch}")
        pending = state.is_open(f"console in {batch}")
        for row in observation.diagnostics:
            kind, digest = row.get("kind"), row.get("grant")
            if kind not in ("console", "notice") or (kind == "console" and not pending):
                continue
            if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                continue
            if (kind, digest) in shown:
                continue
            shown.add((kind, digest))
            preview = f"{digest} · {row.get('file', '')} · {row.get('message', '')}"
            lines.append(fence(preview, 2, 400))
            if kind == "console":
                lines.append("Run the command below yourself to approve this exact startup notice.")
                lines.append(_APPROVE_NOTICE.format(digest))
    return lines


def _raw_console_notes(state: RunState) -> list[str]:
    batches = [o.began.binding.batch for o in state.observations if o.raw_console]
    if not batches:
        return []
    run = run_of(batches[0])
    return [
        f"Note: Raw console errors saved privately in .dokimos/runs/{run}/{RAW_CONSOLE_FILE} "
        f"for {', '.join(batches)}. Inspect directly outside the agent."
    ]


def _deployment_lines(start: Start) -> Iterator[str]:
    if start.configured_revision:
        yield f"Deployment Evidence from config · {start.configured_revision}"
    if fetched := describe(start.versions, start.unrecorded):
        yield "Deployment Evidence from GitLab · " + fetched


def _run_entries(events: list[Event]) -> Iterator[str]:
    for i, event in enumerate(events, 1):
        if isinstance(event, (RefreshJira, Review, Rollout)):
            yield f"Entry {i}\n{display(event)}"


def render(state: RunState, env: ReportEnv, interrupted: bool = False) -> str:
    start, events, reading = state.start, state.events, Grading(state, env)
    graded = {
        c.id: CaseOutcome("BLOCKED") if interrupted else reading.outcome(c.id)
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
    pending, notes = classify(state)
    actions = next_steps(state, uncovered, results)
    builds, missing, gaps = revisions(state)
    lines = [
        f"# /dokimos:{start.command}",
        fence(start.ticket) if start.ticket else "",
        summary(start, results, uncovered, pending) + " · Application " + builds,
        missing,
        *_deployment_lines(start),
        *_run_entries(events),
        " · ".join(f"{s} {list(results.values()).count(s)}" for s in ("PASS", "FAIL", "BLOCKED")),
        *(line for result in graded.values() for line in result.history),
        *(["Observations", fence("\n".join(notes), LIMIT, MAX_RUN)] if notes else []),
        *startup_notices(state),
        *_raw_console_notes(state),
        *cleanup_lines(state.changes),
        *(f"Finding {key} · {', '.join(cases)}" for key, cases in findings.items()),
        *(
            fence(f"Exclusion {e.case} {e.finding} · {e.exclusion}", LIMIT, LIMIT)
            for e in events
            if isinstance(e, Assessment) and e.relevance == "unrelated"
        ),
        scope_text(start, pending + uncovered, scope, actions, gaps),
    ]
    lines.extend(evidence(state, graded, reading.image_bytes))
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
    state: RunState, results: dict[str, CaseOutcome], image_bytes: Callable[[str], int]
) -> list[str]:
    by_case: dict[str | None, list[Event]] = {}
    pending: dict[str, list[Began]] = {}
    for event in state.events:
        by_case.setdefault(case_id(event), []).append(event)
    for action in state.uncertain():
        pending.setdefault(action.binding.case, []).append(action)
    lines = []
    for case in state.start.cases:
        status = results.get(case.id, CaseOutcome("Not rerun"))
        lines.extend(
            case_evidence(
                state.start, case, status, by_case.get(case.id, []), pending.get(case.id, []), image_bytes
            )
        )
    return lines


def case_evidence(
    start: Start,
    case: Case,
    outcome: CaseOutcome,
    related: list[Event],
    pending: list[Began],
    image_bytes: Callable[[str], int],
) -> list[str]:
    checked = [o for o in related if isinstance(o, Observation)]
    images = [image_bytes(o.screenshot) for o in checked if o.screenshot]
    images.extend(image_bytes(o.last_clean[1]) for o in checked if o.last_clean)
    cost = f"{sum(o.duration_ms for o in checked)} ms · {len(images)} captures · {sum(images)} bytes"
    build = revision_label(checked[-1].began.binding, start) if checked else "unrecorded"
    status = outcome.verdict
    badge = " · Ticket + Code" if outcome.rule == "Ticket + Code" else ""
    lines = [
        f"## {case.id} {status} {case.intent}{badge} · Application {build}",
        f"Case Evidence · {cost}",
        display(case),
    ]
    if status == "BLOCKED":
        lines.append(block_reason(related, image_bytes))
    if case.api:
        selected = [o for o in checked if o.began.binding.verify_api]
        if not selected:
            lines.append(f"{case.api.label()} · Gap · {case.api.gap() or 'no selected action'}")
        for obs in selected:
            result = obs.api.summary() if obs.api else "Gap · no evidence"
            lines.append(f"{case.api.label()} · {result} · batch {obs.began.binding.batch}")
    lines.extend(_scans(case, checked))
    lines.extend(display(e) for e in related if not isinstance(e, Batch))
    lines.extend(
        f"Uncertain action on {x.binding.record}. Never replay. Batch {x.binding.batch}. Verify effects."
        for x in pending
    )
    return lines


def _scans(case: Case, checked: list[Observation]) -> Iterator[str]:
    check = case.accessibility
    if not check:
        return
    if check.required and not any(obs.began.binding.scan for obs in checked):
        yield f"{check.label()} · Gap · no scan recorded"
    seen: set[tuple[object, ...]] = set()
    for obs in checked:
        batch = obs.began.binding
        if not batch.scan:
            continue
        state = (batch.revision, batch.record, batch.snapshot_id, obs.route)
        prefix = f"{batch.batch} · {batch.snapshot_id} · {check.label()}"
        if not obs.scan:
            yield f"{prefix} · Gap: unavailable"
            continue
        rows = tuple(row for row in obs.scan.rules if (*state, row) not in seen)
        if rows or obs.scan.gap:
            yield f"{prefix} · {obs.scan.summary(rows, check.required)}"
        seen.update((*state, row) for row in rows)
