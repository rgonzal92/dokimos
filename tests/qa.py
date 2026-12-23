"""Private Phase 0 measurements. All fractions are [numerator, denominator]."""

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any, Literal

from benchmark_knowledge import baseline
from dokimos.core.files import read_regular
from dokimos.jira.client import Ticket
from dokimos.store import db
from dokimos.surface import build_info
from dokimos.surface.context_packet import PacketRequest, packet
from qa_plan import SURFACES, benchmark, stress
from qa_site import ACCOUNTS, GENERATE, Job, verify_job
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


def changes(known_missing: dict[str, list[str]], scores: dict[str, Any]) -> dict[str, Any]:
    """Compare individual omissions against the same frozen answer key."""
    result = {}
    for name, missing in known_missing.items():
        before, now = set(missing), set(scores[name]["missing"])
        if before != now:
            result[name] = {"lost": sorted(now - before), "recovered": sorted(before - now)}
    return result


def pages(body: str) -> list[str]:
    return re.findall(r"(?m)^(/\S+)", body.partition("## Impacted Pages")[2].split("## ")[0])


def synthetic() -> dict[str, Any]:
    results: dict[str, Any] = {}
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
                    conn,
                    cfg,
                    PacketRequest("PROJ-9"),
                    fetch_ticket=lambda *_, s=title: Ticket(s, "", "", ""),
                    run_git=git,
                )
                results[name] = dict(
                    score=score(
                        {"pages": ["/orders", "/other" if name == "partial" else "/invoices"]},
                        {"pages": pages(body)},
                    ),
                    packet=body,
                )
    results["stress"] = stress(SURFACES)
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
    proofs = key.get("threshold_paths")
    if proofs:
        wanted["threshold_trace"] = routes
        found["threshold_trace"] = []
    for symbol, targets in key["impact"].items():
        expected = {}
        for p in targets.split():
            pair = f"{symbol} /{p}"
            wanted["impact"].append(pair)
            component = key["components"].get(p, queries.get(p))
            via = key["via"].get(symbol, {}).get(p)
            chain = " → ".join(filter(None, [component, via, symbol]))
            if symbol == "readThreshold" and proofs:
                chain = proofs["sender"] + proofs["readers"][p]
                trace = "trace /" + p.replace(":id", ":trackerId")
                if chain in raw.get(trace, []):
                    found["threshold_trace"].append("/" + p)
            elif symbol == "readThreshold":
                chain = "shell → readThreshold → " + component
            expected["/" + p] = chain
            wanted["path"].append(pair if proofs else f"/{p} {chain}")
        found["impact"].extend(f"{symbol} {p}" for p in raw[symbol])
        for line in raw["impact " + symbol]:
            if match := re.match(r"(/\S+) \([^)]*\) (.*)", line):
                p, path = match.groups()
                if path.startswith("shared "):
                    found["shared"].append(p + " " + path[7:])
                elif proofs:
                    pair = f"{symbol} {p}"
                    found["path"].append(pair if path == expected.get(p) else f"{pair} {path}")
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
    if "known_missing" in key:
        result["changes"] = changes(key["known_missing"], result)
    result["drift"] = {k: [v, result[k]["recall"]] for k, v in reference.items() if result[k]["recall"] != v}
    missing = sorted("readThreshold " + p for p in routes if p not in ("/admin", "/insights"))
    if result["impact"]["missing"] != missing:
        result["drift"]["missing"] = [missing, result["impact"]["missing"]]
    for name in ("impact_candidates", "links", "operations", "routes"):
        if result[name]["extra"]:
            result["drift"][name + " extra"] = result[name]["extra"]
    for term in ("unresolved", "unsupported", "partial:"):
        result[term] = sorted({s for lines in raw.values() for s in lines if term in s.lower()})
    return result


def command(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.check_output(args, cwd=cwd, text=True, timeout=240).strip()  # noqa: S603 - fixed evaluation commands


def load_json(path: Path) -> Any:
    return json.loads(read_regular(path, limit=32 * 1024 * 1024, private=False))


def review_runs(
    out: Path, trial: dict[str, Any], key: dict[str, Any], data: dict[str, Any], reviews: dict[str, Any]
) -> dict[str, Any]:
    from qa_live import WORKLOAD
    from qa_score import missing_plan_gaps, reported_image, review

    tasks = {
        f"{i}-{attempt}": task
        for i, task in enumerate(WORKLOAD)
        if task in trial.get("workload", [])
        for attempt in (1, 2)
    }
    if tasks:
        for run, usage in data["sessions"].items():
            task = tasks.get(run)
            if (
                not task
                or usage.get("task") != task
                or usage.get("revision") != trial.get("revision")
                or usage.get("instructions", "") != trial.get("instructions", {}).get(task, "")
            ):
                raise ValueError("session inputs differ from frozen trial")
        if reviews.keys() - tasks.keys() - {"controls"}:
            raise ValueError("unknown review session")
    for run in tasks:
        reviews.setdefault(run, [])
    reports = {}
    for run, rows in reviews.items():
        if run == "controls":
            expected = key["cases"]
            targets = []
        else:
            task = tasks[run] if tasks else data["sessions"][run]["task"]
            if task == "test FLEET-104":
                # Numbered ticket criteria are positive requirements for the healthy fixture.
                criteria = re.findall(r"(?m)^(\d+)\. ", data["ticket"])
                expected = {"104." + i: "PASS" for i in criteria}
                targets = key["tickets"]["104"][0].split()
            elif task == "bug-hunt /devices":
                expected = {"devices": key["cases"]["devices"]}
                targets = ["devices"]
            elif task.startswith("run "):
                plan = trial["plan"]
                expected = {
                    i: "PASS"
                    for i in re.findall(
                        r"(?m)^(?:\| )?(D\d+) (?:P\d PLANNED|\| CHECK BEHAVIOR .* PLANNED \|)", plan
                    )
                }
                targets = ["devices", "explorer", "insights"]
            else:
                raise ValueError("unknown workload")
        live = data["mode"] == "live"
        usage = data["sessions"].get(run) if live else None
        historical = "instructions" not in trial
        for row in rows:
            ref = row.get("image", "")
            info = data["images"].get(ref, {})
            case = row.get("case", row["id"] if historical else "")
            row["verified_pixels"] = bool(
                info.get("ink_rows")
                and row.get("verified_pixels")
                and (
                    not live
                    or usage is not None
                    and usage.get("complete", historical) is True
                    and (not usage["task"].startswith("run ") or row["id"] == case)
                    and reported_image(out, run, ref, case, row["id"] in ("104.3", "D2"), data["images"])
                )
            )
        report = review(expected, rows)
        if run in tasks and tasks[run].startswith("run "):
            report["missing_plan_gaps"] = missing_plan_gaps(out / run, trial["plan"], set(expected))
        if targets:
            report["pages"] = score({"pages": targets}, {"pages": report["verified_pages"]})["pages"]
        reports[run] = report
    return reports


def rescore(out: Path) -> dict[str, Any]:
    from qa_score import inspect_images

    frozen = load_json(out / "frozen.json")
    meta = load_json(out / "manifest.json")
    for name, digest in meta.get("inputs", {}).items():
        if hashlib.sha256(frozen[name].encode()).hexdigest() != digest:
            raise ValueError("frozen input changed")
    key = json.loads(frozen["key.json"])
    raw = out / "observations.json"
    data: dict[str, Any] = {"mode": meta["mode"], "reviews": None}
    if meta["mode"] == "source":
        data.update(load_json(out / "measurements.json"))
        data["source"] = source(key, load_json(raw))
    else:
        trial: dict[str, Any] = {}
        images = inspect_images(out) if any(out.rglob("*.png")) else {}
        data["images"] = images
        if meta["mode"] == "browser":
            data["scripted"] = []
            for row in load_json(raw):
                summary = {k: v for k, v in row.items() if k not in ("actions", "screens")}
                actions = row["actions"]
                summary["action_success"] = [sum(bool(a["ok"]) for a in actions), len(actions)]
                cache = [item[1] for a in actions for item in a.get("cache") or []]
                summary["reuse"] = [cache.count("reused"), len(cache)]
                visits = [
                    a for a in actions if a.get("op") == "goto" or (a.get("label") or "").startswith("link ")
                ]
                summary["navigation"] = [sum(bool(a["ok"]) for a in visits), len(visits)]
                summary["passive"] = [a["evidence"] for a in actions]
                summary["errors"] = [a["error"] for a in actions if a["error"]]
                observed = "\n".join(s["observed"] for s in row.get("screens", []))
                observed += "\n".join(summary["errors"])
                if any(a["evidence"].get("download") for a in actions if a["evidence"]):
                    observed += "\ndownload"
                checks = key.get("checkpoints", {}).get(row.get("case_id"), [])
                summary["checkpoints"] = score(
                    {"checks": checks}, {"checks": [c for c in checks if c in observed]}
                )["checks"]
                if row["ticket"] in ("stale", "frame-probe"):
                    summary["rejected"] = bool(actions and actions[-1]["ok"] is False)
                summary["download_contents"] = None
                data["scripted"].append(summary)
        else:
            data["sessions"] = {f.parent.name: load_json(f) for f in sorted(out.glob("*/usage.json"))}
            known = [m["cost"] for m in data["sessions"].values() if m.get("cost") is not None]
            data["known_usd"] = sum(known) if known else None
            trial_file = out / "trial.json"
            if "trial_sha256" in meta or trial_file.exists():
                raw_trial = read_regular(trial_file, limit=1024 * 1024, private=False)
                if "trial_sha256" in meta and hashlib.sha256(raw_trial).hexdigest() != meta["trial_sha256"]:
                    raise ValueError("frozen input changed")
                trial = json.loads(raw_trial)
            total = 2 * len(trial["workload"]) if trial else 6
            data["estimated_usd"] = sum(known) if len(known) == total else None
        review_file = out / "reviews.json"
        if trial or review_file.exists():
            data["ticket"] = frozen["FLEET-104.md"]
            rows = load_json(review_file) if review_file.exists() else {}
            data["reviews"] = review_runs(out, trial, key, data, rows)
            del data["ticket"]
            if trial:
                data["group"] = trial.get("group", "original")
                pairs = [r["autonomous"] for k, r in data["reviews"].items() if k != "controls"]
                data["autonomous"] = [sum(p[i] for p in pairs) for i in (0, 1)]
                if data["autonomous"][1] != (4 if len(trial["workload"]) == 1 else 14):
                    raise ValueError("unexpected trial workload or check count")
    with NamedTemporaryFile("w", dir=out, delete=False) as tmp:
        json.dump(data, tmp, indent=2, sort_keys=True)
    Path(tmp.name).replace(out / "score.json")
    return data


def budget(value: str) -> float | Literal["unlimited"]:
    if value == "unlimited":
        return "unlimited"
    amount = float(value)
    if not math.isfinite(amount) or amount <= 0:
        raise argparse.ArgumentTypeError("use a positive USD amount or unlimited")
    return amount


def plan(out: Path, baseline: Path | None, way: Path) -> None:
    """Save the offline planning report, then show what changed since an earlier one."""
    from qa_compare import BASELINE, show

    out.mkdir(parents=True)
    report = benchmark(way=way)
    (out / "plan.json").write_text(json.dumps(report, indent=1) + "\n")
    changes = show(report, baseline or BASELINE)
    (out / "changes.json").write_text(json.dumps(changes, indent=1) + "\n")


def planning_job(command: str) -> str:
    if not GENERATE.fullmatch(command):
        raise argparse.ArgumentTypeError(
            'use a planning job such as "generate-smoke FLEET-101" or "generate-regression FLEET-109"'
        )
    return command


def finish(out: Path) -> None:
    """Score a planning job from its saved plans, and every other folder from its observations."""
    if (out / "job.json").exists() and GENERATE.fullmatch(verify_job(out)["command"]):
        from qa_cases import score_plans

        print(json.dumps(score_plans(out), indent=1))
    else:
        rescore(out)


def live(out: Path, args: argparse.Namespace, frozen: dict[str, str], manifest: dict[str, Any]) -> None:
    from qa_live import trial

    job = Job(args.job, "", args.role) if args.job else None
    ticket = frozen[f"{job.ticket if job else 'FLEET-104'}.md"]
    selected, rules = args.selected_only, args.with_rules
    trial(ROOT, WAY, out, args.budget, selected, rules, ticket=ticket, manifest=manifest, job=job)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["source", "browser", "live", "score", "plan"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--budget", type=budget)
    parser.add_argument("--selected-only", action="store_true")
    parser.add_argument("--with-rules", action="store_true", help="quote explicit user rules in live trials")
    parser.add_argument("--job", type=planning_job, help='live planning, such as "generate-smoke FLEET-101"')
    parser.add_argument("--role", choices=sorted(ACCOUNTS), default="Administrator", help="account for --job")
    parser.add_argument("--baseline", type=Path, help="earlier plan.json to compare a plan report with")
    parser.add_argument("--wayline", type=Path, help="practice app for a plan report, by default its sibling")
    args = parser.parse_args()
    if (args.baseline or args.wayline) and args.mode != "plan":
        parser.error("--baseline and --wayline require plan mode")
    if (args.with_rules or args.job) and args.mode != "live":
        parser.error("--with-rules and --job require live mode")
    if args.job and (args.with_rules or args.selected_only):
        parser.error("--job runs alone, without --with-rules or --selected-only")
    out = args.folder.resolve()
    os.umask(0o077)
    if args.mode == "score":
        finish(out)
        return
    if args.mode == "plan":
        plan(out, args.baseline, (args.wayline or WAY).resolve())
        return
    if args.mode == "live" and args.budget is None:
        parser.error("live trials require --budget USD or --budget unlimited")
    out.mkdir(parents=True)
    os.environ["DOKIMOS_CHECKOUT"] = str(ROOT)
    inputs = [SC / "key.json", SC / "source_baseline.json", *sorted(SC.glob("FLEET-*.md"))]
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
    raw = out / "observations.json"
    if args.mode == "live":
        live(out, args, frozen, metadata)
    else:
        (out / "manifest.json").write_text(json.dumps(metadata, indent=2))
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
    finish(out)


if __name__ == "__main__":
    main()
