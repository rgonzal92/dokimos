"""Independent scoring for private first/repeat comparisons. Keep legacy scores separate."""

import json
from collections import defaultdict
from contextlib import chdir
from hashlib import sha256
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from typing import Any

from dokimos.core.files import read_regular
from dokimos.core.grading import current_revision, outcome
from dokimos.core.run_events import Assessment, Case, Event, Observation, Start
from qa_score import journal, missing_plan_gaps
from qa_site import verify_job

VERDICTS = ("PASS", "FAIL", "BLOCKED")


def compare(key: dict[str, str], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Count every requested check once. Retain every incorrect or unsupported claim."""
    if not key or any(not name or status not in VERDICTS for name, status in key.items()):
        raise ValueError("invalid expected checks")
    matrix = {k: dict.fromkeys((*VERDICTS, "invalid", "missing"), 0) for k in VERDICTS}
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unsupported = []
    findings = []
    for index, row in enumerate(rows):
        name, status = row["id"], row["reported"]
        groups[name].append(row)
        if key.get(name) != status or row.get("supported") is not True:
            unsupported.append(index)
        if status == "FAIL" and (key.get(name) != "FAIL" or row.get("supported") is not True):
            findings.append(index)
    done, blocked, missed = [], [], []
    for name, expected in key.items():
        matches = groups.get(name, [])
        reported = {r["reported"] for r in matches}
        status = "missing" if not matches else "invalid"
        if len(reported) == 1 and next(iter(reported)) in VERDICTS:
            status = next(iter(reported))
        matrix[expected][status] += 1
        supported = expected == status and all(r.get("supported") is True for r in matches)
        if expected == "FAIL" and not supported:
            missed.append(name)
        if supported and status == "BLOCKED":
            blocked.append(name)
        elif supported and all(r.get("interventions") == 0 for r in matches):
            done.append(name)
    return dict(
        verdicts=matrix,
        eligible=[len(done), sum(x != "BLOCKED" for x in key.values())],
        all=[len(done), len(key)],
        completed=done,
        correct_blocks=blocked,
        missed=missed,
        duplicates=len(rows) - len(groups),
        unsupported=unsupported,
        false_findings=findings,
        unrequested=sorted(set(groups) - set(key)),
    )


def checkpoints(observed: list[tuple[str, str]], cited: list[tuple[str, str]], *, transition: bool) -> bool:
    """Check the ordered set of same-attempt captures. Content still needs independent inspection."""
    if not observed or not cited or cited[-1] != observed[-1]:
        return False
    if transition and (len(cited) < 2 or cited[0] != observed[0]):
        return False
    if len({identity for identity, _ in cited}) != 1 or len({digest for _, digest in cited}) != len(cited):
        return False
    sequence = iter(observed)
    return all(item in sequence for item in cited)


def claims(folder: Path, job: dict[str, Any], notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bind the private transcription to the actual selected cases, decisions and unmodified files."""
    reports = list((folder / "runs").glob("*/report.jsonl"))
    if not reports and not notes:
        return []
    if len(reports) != 1:
        raise ValueError("expected one report")
    report = reports[0]
    events = journal(report)
    if not events or not isinstance(start := events[0], Start):
        raise ValueError("invalid journal")
    command, _, target = job["command"].partition(" ")
    if start.command != command or (command == "test" and start.ticket != target):
        raise ValueError("unexpected report scope")
    if command == "run" and missing_plan_gaps(folder, job["plan"], set(target.split()[1:])) != []:
        raise ValueError("selection or inherited gap missing")
    cases = {c.id: c for c in start.cases if c.id in start.selected}
    if {n["case"] for n in notes} != set(cases):
        raise ValueError("unaccounted report case")
    rows = []
    with TemporaryDirectory() as temp:
        runs = Path(temp) / ".dokimos/runs"
        runs.mkdir(parents=True, mode=0o700)
        copytree(report.parent, runs / report.parent.name, symlinks=True)
        with chdir(temp):
            revision = current_revision(start, events)
            for note in notes:
                case = cases[note["case"]]
                status = outcome(start, case, events, {}, revision, [])
                supported = note.get("checked") is True and bool(note.get("reason", "").strip())
                if status != "BLOCKED":
                    supported &= proof_matches(events, job, report.parent.name, case, note)
                rows.append(dict(note, reported=status, supported=supported))
    return rows


def proof_matches(
    events: list[Event], job: dict[str, Any], run: str, case: Case, note: dict[str, Any]
) -> bool:
    attempt = note.get("attempt")
    seen = []
    for event in events:
        if not isinstance(event, Observation):
            continue
        batch = event.began.binding
        if batch.case != case.id or batch.attempt != attempt:
            continue
        if (
            not event.has_counts()
            or batch.revision != job["revision"]
            or f"build={batch.build}" not in job["build"].split()
            or event.completed != len(event.began.ops)
        ):
            return False
        if event.screenshot:
            image = Path(event.screenshot)
            if image.parent != Path(".dokimos/runs") / run:
                return False
            data = read_regular(image, limit=16 * 1024 * 1024, private=False)
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                return False
            seen.append((batch.record, sha256(data).hexdigest()))
    if not seen or not any(
        isinstance(e, Assessment) and e.case == case.id and e.attempt == attempt for e in events
    ):
        return False
    cited = [(seen[-1][0], digest) for digest in note.get("captures", [])]
    return checkpoints(seen, cited, transition=case.transition or note.get("transition", False))


def score_pair(
    out: Path, key: dict[str, str], notes: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    job = verify_job(out)
    results = []
    if set(notes) - {"0-1", "0-2"}:
        raise ValueError("unknown attempt")
    for name in ("0-1", "0-2"):
        folder = out / name
        usage = folder / "usage.json"
        rows = []
        if usage.exists():
            record = json.loads(read_regular(usage, limit=1024 * 1024, private=False))
            if any(
                record.get(k) != job[j]
                for k, j in (("task", "command"), ("revision", "revision"), ("instructions", "instructions"))
            ):
                raise ValueError("session inputs differ from frozen job")
            if record.get("complete") is True:
                rows = claims(folder, job, notes.get(name, []))
        results.append(dict(compare(key, rows), claims=rows))
    return results
