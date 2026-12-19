"""Compare private reviewer transcriptions with independently frozen cases."""

import base64
import hashlib
from collections import Counter
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright


def review(key: dict[str, str], rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = Counter(key.values())
    reports = Counter(r["reported"] for r in rows)
    seen = set()
    confirmed = set()
    unsupported = set()
    wrong: Counter[str] = Counter()
    autonomous = 0
    duplicates = 0
    for row in rows:
        case = row["id"]
        verdict = row["reported"]
        if case in seen:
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
        correct = expected == verdict and (verdict == "BLOCKED" or evidence)
        if not correct:
            wrong[verdict] += 1
        elif case not in seen and verdict != "BLOCKED" and row.get("interventions") == 0:
            autonomous += 1
        seen.add(case)
        if finding := row.get("finding"):
            if correct and verdict == "FAIL" and finding == case:
                confirmed.add(case)
            else:
                unsupported.add(finding)

    def rate(field: str) -> list[int]:
        available = [r[field] for r in rows if r.get(field) is not None]
        return [sum(available), len(available)]

    return dict(
        counts={v: [counts[v], reports[v]] for v in ("PASS", "FAIL", "BLOCKED")},
        incorrect={v: [wrong[v], reports[v]] for v in ("PASS", "FAIL", "BLOCKED")},
        coverage=[len(seen & key.keys()), len(key)],
        relevance=[len(seen & key.keys()), len(seen)],
        duplicates=duplicates,
        confirmed=sorted(confirmed),
        unsupported=sorted(unsupported),
        missed=sorted(k for k, v in key.items() if v == "FAIL" and k not in confirmed),
        autonomous=[autonomous, len(key)],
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
        for image in sorted(out.rglob("*.png")):
            data = image.read_bytes()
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
