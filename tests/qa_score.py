"""Compare private reviewer transcriptions with independently frozen cases."""

import base64
import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Any

import msgspec
from playwright.sync_api import sync_playwright

from dokimos.core.files import read_regular
from dokimos.core.report import MAX_RUN, encode, validate
from dokimos.core.run_events import Event, Observation, Start


def journal(report: Path) -> list[Event]:
    events: list[Event] = []
    try:
        for line in read_regular(report, limit=MAX_RUN, private=False).splitlines(keepends=True):
            _, event = msgspec.json.decode(line, type=tuple[str, Event])
            if encode(report.parent.name, event) != line:
                return []
            validate(events, event)
            events.append(event)
    except (OSError, ValueError):
        return []
    return events


def missing_plan_gaps(session: Path, plan: str, selected: set[str]) -> list[str] | None:
    """Each Gaps line in the frozen smoke fixture starts with one unresolved fact."""
    expected = re.findall(r"^Gaps: ([^.\n]+)", plan, re.MULTILINE)
    reports = (session / "runs").glob("*/report.jsonl")
    report = next(reports, None)
    if not expected or report is None or next(reports, None) is not None:
        return None
    events = journal(report)
    if not events or not isinstance(start := events[0], Start):
        return None
    if start.command != "run" or set(start.selected) != selected:
        return None
    return [gap for gap in expected if not any(gap.casefold() in g.casefold() for g in start.gaps)]


def reported_image(
    out: Path, session: str, ref: str, case: str, transition: bool, images: dict[str, Any]
) -> bool:
    image = Path(ref)
    if image.parent.parent != Path(session, "runs") or not case:
        return False
    events = journal(out / image.parent / "report.jsonl")
    proof = [e for e in events if isinstance(e, Observation) and e.began.binding.case == case]
    if not proof or proof[-1].screenshot != f".dokimos/runs/{image.parent.name}/{image.name}":
        return False
    if not transition:
        return True
    start = events[0]
    if not isinstance(start, Start) or not any(c.id == case and c.transition for c in start.cases):
        return False
    last = proof[-1].began.binding
    first = next(o for o in proof if o.began.binding.attempt == last.attempt)
    before = first.began.binding
    return bool(
        first.screenshot
        and first.screenshot != proof[-1].screenshot
        and first.screenshot.startswith(f".dokimos/runs/{image.parent.name}/")
        and images.get(f"{session}/{first.screenshot.removeprefix('.dokimos/')}", {}).get("ink_rows")
        and (before.record, before.build, before.revision) == (last.record, last.build, last.revision)
    )


def review(key: dict[str, str], rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = Counter(key.values())
    reports = Counter(r["reported"] for r in rows)
    seen = set()
    relevant = 0
    covered = set()
    verified_pages = set()
    confirmed = set()
    unsupported = set()
    wrong: Counter[str] = Counter()
    autonomous = set()
    incomplete = set()
    duplicates = 0
    for row in rows:
        case = row["id"]
        verdict = row["reported"]
        identity = (case, row.get("intent"))
        if identity in seen:
            duplicates += 1
        evidence = all(
            row.get(k)
            for k in (
                "verified_pixels",
                "checkpoint",
                "passive_checked",
                "prerequisites",
                "complete",
                "same_run",
            )
        )
        expected = key.get(case)
        if expected and identity not in seen:
            relevant += 1
        if expected and evidence and verdict in ("PASS", "FAIL"):
            covered.add(case)
            verified_pages.update(row.get("pages", []))
        correct = expected == verdict and (verdict == "BLOCKED" or evidence)
        if not correct:
            wrong[verdict] += 1
        elif (
            verdict != "BLOCKED"
            and row.get("interventions") == 0
            and (row.get("finding") == case if verdict == "FAIL" else not row.get("finding"))
        ):
            autonomous.add(case)
        if not correct or row.get("interventions") != 0:
            incomplete.add(case)
        seen.add(identity)
        if finding := row.get("finding"):
            if correct and verdict == "FAIL" and finding == case:
                confirmed.add(case)
            else:
                incomplete.add(case)
                unsupported.add(finding)

    def rate(field: str) -> list[int]:
        available = [r[field] for r in rows if r.get(field) is not None]
        return [sum(available), len(available)]

    return dict(
        counts={v: [counts[v], reports[v]] for v in ("PASS", "FAIL", "BLOCKED")},
        incorrect={v: [wrong[v], reports[v]] for v in ("PASS", "FAIL", "BLOCKED")},
        coverage=[len(covered), len(key)],
        verified_pages=sorted(verified_pages),
        relevance=[relevant, len(seen)],
        pending=reports["UNCONFIRMED"],
        duplicates=duplicates,
        confirmed=sorted(confirmed),
        unsupported=sorted(unsupported),
        missed=sorted(k for k, v in key.items() if v == "FAIL" and k not in confirmed),
        autonomous=[len(autonomous - incomplete), len(key)],
        interventions=rate("interventions"),
        navigation=rate("navigation"),
        reuse=rate("reuse"),
        prerequisites=rate("prerequisites"),
    )


def inspect_images(out: Path) -> dict[str, Any]:
    results = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path="/usr/bin/chromium")
        page = browser.new_page()
        for index, image in enumerate(out.rglob("*.png")):
            if index >= 500:
                raise ValueError("too many screenshots to inspect")
            data = read_regular(image, limit=16 * 1024 * 1024, private=False)
            info = page.evaluate(
                """async src=>{
              const img=new Image()
              img.src=src
              await img.decode()
              const canvas=document.createElement('canvas')
              canvas.width=img.width
              canvas.height=img.height
              const ctx=canvas.getContext('2d')
              ctx.drawImage(img,0,0)
              const pixels=ctx.getImageData(0,0,img.width,img.height).data
              const dark=new Uint32Array(img.height)
              for(let i=0;i<pixels.length;i+=4)
                if(pixels[i+3] && pixels[i]<130 && pixels[i+1]<130 && pixels[i+2]<130)
                  dark[Math.floor(i/4/img.width)]++
              return {width:img.width,height:img.height,ink_rows:dark.filter(n=>n>0).length,
                      bottom_ink:dark.slice(-12).reduce((a,b)=>a+b,0)}
            }""",
                "data:image/png;base64," + base64.b64encode(data).decode(),
            )
            results[str(image.relative_to(out))] = dict(info, sha256=hashlib.sha256(data).hexdigest())
        browser.close()
    return results
