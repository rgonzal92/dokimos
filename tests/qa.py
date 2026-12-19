"""Private Phase 0 measurements. All fractions are [numerator, denominator]."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from benchmark_knowledge import baseline
from dokimos.jira.client import Ticket
from dokimos.store import db
from dokimos.surface import build_info
from dokimos.surface.context_packet import packet
from sample_code import workspace


def score(key: dict[str, list[str]], actual: dict[str, list[str]]) -> dict[str, Any]:
    result = {}
    for name, items in key.items():
        wanted = set(items)
        found = set(actual.get(name, []))
        hits = len(wanted & found)
        result[name] = dict(
            precision=[hits, len(found)],
            recall=[hits, len(wanted)],
            missing=sorted(wanted - found),
            extra=sorted(found - wanted),
        )
    return result


ROOT = Path(__file__).resolve().parents[1]
WAY = ROOT.parent / "dokimos-test-app"
SC = WAY / "scenarios"


def pages(body: str) -> list[str]:
    return re.findall(r"(?m)^(/\S+)", body.partition("## Impacted Pages")[2].split("## ")[0])


def synthetic() -> dict[str, Any]:
    results = {}
    with TemporaryDirectory() as tmp:
        app = Path(tmp)
        cfg = workspace(app)
        (app / "web/Sibling.tsx").write_text("export function Sibling(){return <Other/>}")
        with closing(db.connect(app / "state.db")) as conn:
            for name, file, title in [
                ("partial", "Orders.tsx", "Orders and Other"),
                ("absent", "", "StatusBadge"),
                ("misleading", "Sibling.tsx", "Other"),
                ("alias", "Badge.tsx", "Badge"),
                ("clipped", "", "StatusBadge " + "noise " * 3000),
            ]:

                def git(root: Path, *args: str, change: str = file) -> str | None:
                    if root.name == "web" and "--extended-regexp" in args:
                        return change + "\0" if change else ""
                    return None

                body = packet(
                    conn, cfg, "PROJ-9", fetch_ticket=lambda *_, s=title: Ticket(s, "", "", ""), run_git=git
                )
                results[name] = dict(
                    score=score(
                        {"pages": ["/orders", "/other" if name == "partial" else "/invoices"]},
                        {"pages": pages(body)},
                    ),
                    packet=body,
                )
    return results


def source(key: dict[str, Any], raw: dict[str, list[str]]) -> dict[str, Any]:
    queries = key["queries"]
    routes = ["/" + p for p in [*queries, "admin"]]
    wanted = {
        "routes": routes,
        "trace": routes,
        "operations": list(queries.values()),
        "links": [f"/{p} {v}" for p, v in queries.items()],
        "threshold": routes,
    }
    found = {
        k: [v.replace(":trackerId", ":id") for v in raw[name]]
        for k, name in zip(
            wanted,
            [
                "Indexed routes",
                "Pages traced to source",
                "GraphQL operations",
                "Page to query",
                "readThreshold",
            ],
            strict=True,
        )
    }
    for label in ("impact", "find", "path", "context", "tests", "controls", "shared"):
        wanted[label] = []
        found[label] = []
    for symbol, targets in key["impact"].items():
        for p in targets.split():
            wanted["impact"].append(f"{symbol} /{p}")
            component = key["components"].get(p, queries.get(p))
            via = key["via"].get(symbol, {}).get(p)
            chain = " → ".join(filter(None, [component, via, symbol]))
            if symbol == "readThreshold":
                chain = "shell → readThreshold → " + component
            wanted["path"].append(f"/{p} {chain}")
        found["impact"].extend(f"{symbol} {p}" for p in raw[symbol])
        for line in raw["impact " + symbol]:
            if match := re.match(r"(/\S+) \([^)]*\) (.*)", line):
                p, path = match.groups()
                if path.startswith("shared "):
                    found["shared"].append(p + " " + path[7:])
                else:
                    found["path"].append(p + " " + path)
        found["find"].extend(symbol + " " + s.split()[0] for s in raw["find " + symbol] if s.startswith("/"))
    wanted["find"] = wanted["impact"]
    wanted["shared"] = [f"/{p} {v}" for p, v in key["shared"].items()]
    for ticket, (targets, control, _, specs, *_) in key["tickets"].items():
        body = "\n".join(raw["FLEET-" + ticket])
        wanted["context"].extend(ticket + " /" + p for p in targets.split())
        found["context"].extend(ticket + " " + p for p in pages(body))
        wanted["tests"].extend(ticket + " " + s for s in specs.split())
        found["tests"].extend(ticket + " " + s for s in re.findall(r"([\w-]+)\.spec\.ts", body))
        wanted["controls"].extend(f"/{p} {control}" for p in key["control_pages"][ticket].split())
    names = {row[1] for row in key["tickets"].values()}
    found["controls"] = [c for c in raw["controls"] if c.partition(" ")[2] in names]
    result = score(wanted, found)
    reference = {
        "impact": [27, 36],
        "routes": [11, 11],
        "links": [10, 10],
        "operations": [10, 10],
        "shared": [5, 5],
        "threshold": [2, 11],
    }
    reference["impact_candidates"] = [5, 5]
    result["impact_candidates"] = score(
        {"pages": ["DeviceDetails /" + p for p in key["shared"]]}, {"pages": result["impact"]["extra"]}
    )["pages"]
    result["drift"] = {k: [v, result[k]["recall"]] for k, v in reference.items() if result[k]["recall"] != v}
    for term in ("unresolved", "unsupported", "partial:"):
        result[term] = sorted({s for lines in raw.values() for s in lines if term in s.lower()})
    return result


def command(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.check_output(args, cwd=cwd, text=True).strip()  # noqa: S603


def rescore(out: Path) -> dict[str, Any]:
    from qa_score import inspect_images, review

    frozen = json.loads((out / "frozen.json").read_text())
    meta = json.loads((out / "manifest.json").read_text())
    for name, digest in meta.get("inputs", {}).items():
        if hashlib.sha256(frozen[name].encode()).hexdigest() != digest:
            raise ValueError("frozen input changed")
    key = json.loads(frozen["key.json"])
    raw = out / "observations.json"
    data: dict[str, Any] = {"mode": meta["mode"], "reviews": None}
    if meta["mode"] == "source":
        data.update(json.loads((out / "measurements.json").read_text()))
        data["source"] = source(key, json.loads(raw.read_text()))
    else:
        images = inspect_images(out) if any(out.rglob("*.png")) else {}
        data["images"] = images
        if meta["mode"] == "browser":
            data["scripted"] = []
            for row in json.loads(raw.read_text()):
                summary = {k: v for k, v in row.items() if k not in ("actions", "screens")}
                actions = row["actions"]
                summary["action_success"] = [sum(bool(a["ok"]) for a in actions), len(actions)]
                cache = [item[1] for a in actions for item in a.get("cache") or []]
                summary["reuse"] = [cache.count("reused"), len(cache)]
                summary["passive"] = [a["evidence"] for a in actions]
                summary["errors"] = [a["error"] for a in actions if a["error"]]
                summary["download_contents"] = None
                data["scripted"].append(summary)
        else:
            data["sessions"] = {
                f.parent.name: json.loads(f.read_text()) for f in sorted(out.glob("*/usage.json"))
            }
            data["estimated_usd"] = sum(item["cost"] for item in data["sessions"].values())
        if (out / "reviews.json").exists():
            data["reviews"] = {}
            for run, rows in json.loads((out / "reviews.json").read_text()).items():
                ticket = run.startswith("0-")
                ids = (
                    ["104.1", "104.2", "104.3", "104.4"]
                    if ticket
                    else (["D1", "D2"] if run.startswith("2-") else ["devices"])
                )
                expected = (
                    {k: key["cases"].get(k, "PASS") for k in ids} if run != "controls" else key["cases"]
                )
                for row in rows:
                    ref = row.get("image", "")
                    info = images.get(ref, {})
                    row["verified_pixels"] = bool(
                        info.get("ink_rows")
                        and row.get("verified_pixels")
                        and (meta["mode"] != "live" or ref.startswith(run + "/runs/"))
                    )
                report = review(expected, rows)
                if run != "controls":
                    targets = key["tickets"]["104"][0].split() if ticket else ["devices"]
                    report["pages"] = score(
                        {"pages": targets}, {"pages": [p for r in rows for p in r.get("pages", [])]}
                    )
                data["reviews"][run] = report
    (out / "score.json").write_text(json.dumps(data, indent=2, sort_keys=True))
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["source", "browser", "live", "score"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--budget", type=float)
    args = parser.parse_args()
    out = args.folder.resolve()
    os.umask(0o077)
    if args.mode == "score":
        rescore(out)
        return
    out.mkdir(parents=True)
    os.environ["DOKIMOS_CHECKOUT"] = str(ROOT)
    inputs = [SC / "key.json", *sorted(SC.glob("FLEET-*.md"))]
    frozen = {f.name: f.read_text() for f in inputs}
    (out / "frozen.json").write_text(json.dumps(frozen))
    metadata = dict(
        mode=args.mode,
        roots=[str(ROOT), str(WAY)],
        seed="Wayline 09:00 / 5 minutes",
        browser_mode="saved Viewer" if args.mode == "live" else "temporary",
        build=build_info(),
        browser=command("/usr/bin/chromium", "--version"),
        revisions={r.name: command("git", "rev-parse", "HEAD", cwd=r) for r in (ROOT, WAY)},
        inputs={k: hashlib.sha256(v.encode()).hexdigest() for k, v in frozen.items()},
    )
    (out / "manifest.json").write_text(json.dumps(metadata, indent=2))
    raw = out / "observations.json"
    if args.mode == "live":
        from qa_live import trial

        trial(ROOT, WAY, out, args.budget)
    if args.mode == "source":
        try:
            command(sys.executable, str(SC / "check_source.py"), "--json", str(raw), cwd=WAY)
        except subprocess.CalledProcessError:
            if not raw.exists():
                raise
            print("Wayline baseline changed. Inspect score.json for differences.", file=sys.stderr)
        data = dict(synthetic=synthetic(), performance=baseline())
        (out / "measurements.json").write_text(json.dumps(data))
    if args.mode == "browser":
        command(sys.executable, str(SC / "check_browser.py"), "--json", str(raw), cwd=WAY)
    rescore(out)


if __name__ == "__main__":
    main()
