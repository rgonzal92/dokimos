"""Resolve one opening item at a time. Only new appends need current authority."""

from collections import Counter

from dokimos.core import SettingsError
from dokimos.core.grading import current_revision, outcome
from dokimos.core.run_events import Assessment, Batch, Decision, Event, Review, Start


def items(start: Start) -> dict[str, str]:
    return {
        f"{prefix}{i}": text
        for prefix, entries in (("g", start.gaps), ("q", start.questions))
        for i, text in enumerate(entries, 1)
        if f"{prefix}{i}" not in start.advisories
    }


def states(opening: dict[str, str], events: list[Event]) -> dict[str, int]:
    """Positive journal positions close an item. Negative positions reopen it."""
    state = dict.fromkeys(opening, 0)
    for number, event in enumerate(events, 1):
        if not isinstance(event, Review):
            continue
        if event.item:
            state[event.item] = -number if event.source == "correction" else number
        elif event.resolved:
            for key, text in opening.items():
                if text in event.resolved:
                    state[key] = number
    return state


def check_scope(start: Start) -> None:
    if start.advisories:
        required = set(start.criteria + start.pages + start.questions)
        required.update(p for c in start.cases for p in c.prerequisites)

        def normalize(text: str) -> str:
            return " ".join(text.casefold().split())

        counts = Counter(map(normalize, start.gaps))
        counts.update(map(normalize, required))
        indexed = {f"g{i}": text for i, text in enumerate(start.gaps, 1)}
        for key in start.advisories:
            text = indexed.get(key, "")
            if not text.strip() or not text.isprintable() or counts[normalize(text)] != 1:
                raise SettingsError("Use a distinct, non-required gap ID for each advisory.")
    opening = items(start)
    if start.observations.keys() & start.requirements.keys():
        raise SettingsError("Use each item in only one of start.observations or start.requirements.")
    for name, links in (("observations", start.observations), ("requirements", start.requirements)):
        for key, case in links.items():
            if key not in opening or case not in start.selected:
                raise SettingsError(
                    f"Link start.{name} from a blocking gap or question ID to a selected case."
                )


def check_observation(start: Start, events: list[Event], event: Review) -> None:
    case = next((c for c in start.cases if c.id == start.observations.get(event.item)), None)
    if not case or outcome(start, case, events, {}, current_revision(start, events), []) != "PASS":
        raise SettingsError("review.item needs a bound, passing observation. Leave unproven facts open.")
    claim = next((e for e in reversed(events) if isinstance(e, Assessment) and e.case == case.id), None)
    if not claim or not claim.decisive:
        raise SettingsError("Keep review.item open without a decisive assessment.")
    if claim.batch != event.reference:
        raise SettingsError("Copy review.reference from the bound passing assessment's batch ID.")
    if claim.actual != event.evidence:
        raise SettingsError("Copy review.evidence from the bound assessment's exact actual result.")


def validate(run: str, start: Start, events: list[Event], event: Review) -> None:
    opening = items(start)
    if not (event.item or event.reference or event.source or event.after):
        if set(event.resolved).intersection(opening.values()):
            raise SettingsError("Resolve one opening item with its source and reference.")
        return
    if event.item not in opening:
        raise SettingsError("Copy review.item from a blocking gap or question ID in this report.")
    if event.counts or event.reset_id:
        raise SettingsError("Record review.counts and reset_id separately from review.item.")
    for field in ("evidence", "reference"):
        if not getattr(event, field).strip():
            raise SettingsError(f"Supply review.{field} from the matching source for this item.")
    position = states(opening, events)[event.item]
    text = opening[event.item]
    if event.source == "correction":
        correct(run, events, event, position, list(opening.values()).count(text))
        return
    validate_source(start, events, event, position, text)


def validate_source(start: Start, events: list[Event], event: Review, position: int, text: str) -> None:
    if position > 0:
        raise SettingsError("Already resolved review.item. Use a correction for a mistaken resolution.")
    if event.after != -position:
        raise SettingsError("Use the reopening entry number for review.after, or omit it for a new item.")
    if event.resolved != [text]:
        raise SettingsError("Copy just the original text of review.item into review.resolved.")
    if event.source == "observation" and event.item in start.observations:
        check_observation(start, events, event)
        return
    if event.source == "rule" and event.item in start.requirements:
        return
    if event.source != "user":
        raise SettingsError(
            "Use an approved review.source for this item. Sign-in cannot prove a requirement."
        )


def correct(run: str, events: list[Event], event: Review, position: int, occurrences: int) -> None:
    if position <= 0:
        raise SettingsError("Only correct a currently resolved review.item.")
    if event.reference != f"{run}:{position}":
        raise SettingsError("Copy review.reference as RUN:ENTRY from the resolution being corrected.")
    if event.resolved or event.after:
        raise SettingsError("Omit review.resolved and review.after when recording a correction.")
    original = events[position - 1]
    if isinstance(original, Review) and not original.item and occurrences != 1:
        raise SettingsError("Ambiguous historical answer. Keep the original and follow up explicitly.")


def reassess(start: Start, events: list[Event], batch: Batch) -> None:
    if not any(isinstance(e, Review) and e.source == "correction" for e in events):
        return
    for key, position in states(items(start), events).items():
        if key in start.observations or start.requirements.get(key, batch.case) != batch.case:
            continue
        if position < 0:
            raise SettingsError("A required condition was reopened. Resolve it before dependent work.")
        if position and isinstance(answer := events[position - 1], Review) and answer.after:
            if not any(isinstance(e, Decision) and e.case == batch.case for e in events[position:]):
                raise SettingsError("Reassess the corrected requirement in a new decision.")


def next_steps(start: Start, events: list[Event], uncovered: list[str], results: dict[str, str]) -> list[str]:
    opening = items(start)
    state = states(opening, events)
    pending = []
    batches = {e.case: e.batch for e in events if isinstance(e, Assessment)}
    for key, position in state.items():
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


def validate_reset(self: Review, events: list["Event"]) -> None:
    import re

    if not self.counts or any(not k.startswith("unassigned_") or n <= 0 for k, n in self.counts.items()):
        raise SettingsError("Copy only the unassigned counts from browser_reset.")
    if not re.fullmatch("[0-9a-f]{16}", self.reset_id):
        raise SettingsError("Use the reset_id from browser_reset. Never copy saved batch counts.")
    if any(isinstance(e, Review) and e.reset_id == self.reset_id for e in events):
        raise SettingsError("Reset already recorded. Review the report without repeating the reset.")
