"""Offline replay. Report distributions, never use wall-clock thresholds in parallel CI."""

import argparse
import json
import math
import resource
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from dokimos.codemap.sync import SyncResult, sync_repos
from dokimos.codemap.trace import TraceQuery, explain
from dokimos.core.config import load_config
from dokimos.core.models import Locator
from dokimos.store import db, navigation
from dokimos.store.codemap_store import compute_impact
from runtime_fixture import prepared_runtime
from test_knowledge import QUESTION, signals

ROOT = Path(__file__).resolve().parents[1]


def measure(fn: Callable[[], object], runs: int) -> list[float]:
    samples = []
    for _ in range(runs):
        start = time.perf_counter_ns()
        fn()
        samples.append((time.perf_counter_ns() - start) / 1_000_000)
    samples.sort()
    return [round(samples[math.ceil(runs * p) - 1], 3) for p in (0.50, 0.95, 0.99)]


def noise(app: Path, files: int) -> None:
    for index in range(files):
        code = "\n".join(
            f"export function Feature{index}Part{i}(){{return <><Layout/><Banner/><Nav/></>}}"
            for i in range(10)
        )
        if index % 8 == 0:
            code += f'\nconst route{index}=<Route path="/view/{index}" element={{<Feature{index}Part0/>}}/>'
        (app / f"web/View{index}.tsx").write_text(code)
    (app / "web/Shared.tsx").write_text(
        "\n".join(f"function {k}(){{return null}}" for k in ("Layout", "Banner", "Nav"))
    )


def launcher(data: Path, app: Path) -> list[str]:
    prepared_runtime(data, ROOT)
    return [str(ROOT / "scripts/dokimos"), str(data), str(app)]


def planning(app: Path, size: int) -> None:
    """30 pages with a toggleable 9,031-definition sibling of the requested panel."""
    web = app / "web"
    web.mkdir()
    (app / ".dokimos").mkdir(mode=0o700)
    config = '[app]\nbase_url="https://app.example.test"\n'
    for i in range(10 if size == 4400 else 1):
        name = "web" if i == 0 else "tests" if i == 1 else f"api{i}"
        folder = app / name
        role = "frontend" if i == 0 else "tests" if i == 1 else "backend"
        config += f'[[repos]]\nid="{name}"\nrole="{role}"\nroot="{folder}"\n'
        if not i:
            continue
        folder.mkdir()
        if i == 1:
            for j in range(8):
                (folder / f"Go{j}.spec.ts").write_text("test('target',async()=>{await page.goto('/items')})")
        else:
            for j in range(299):
                (folder / f"Svc{j}.cs").write_text(
                    f'[Route("s{i}")] class Svc{j}Controller {{\n'
                    f'[HttpGet("row{j}")] public string Status{j}() => "ok";\n}}'
                )
    (app / ".dokimos/config.toml").write_text(config)
    (web / "routes.tsx").write_text(
        "import {Items} from './Items'\nconst r=[{path:'/items',Component:Items}]"
    )
    (web / "Items.tsx").write_text("""import {SelectedItemDetailsPanel} from './Panel'
import {Shelf} from './Shelf'
export function Items({flags}){
 function pick(item){setSelected(item)}
 return <><button onClick={pick}/>{flags.showPanel && selected && <SelectedItemDetailsPanel/>}<Shelf/></>
}""")
    (web / "Panel.tsx").write_text(
        "export function SelectedItemDetailsPanel(){return <b>{selected.label}</b>}"
    )

    def group(name: str, children: list[str], local: bool = False) -> None:
        defs = "".join(
            f"function {n}(){{return <span/>}}\n" if local else f"import {{{n}}} from './{n}'\n"
            for n in children
        )
        body = "".join(f"<{n}/>" for n in children)
        (web / f"{name}.tsx").write_text(defs + f"export function {name}(){{return <>{body}</>}}")

    for i in range(1800):
        group(f"Bucket{i}", [f"Leaf{i}Part{j}" for j in range(4)], True)
    for i in range(30):
        group(f"Section{i}", [f"Bucket{i * 60 + j}" for j in range(60)])
    group("Shelf", [f"Section{i}" for i in range(30)])
    for i in range(166):
        route = f'\nconst r=<Route path="/view/{i}" element={{<View{i}/>}}/>' if i < 29 else ""
        (web / f"View{i}.tsx").write_text(f"export function View{i}(){{return null}}" + route)


def benchmark(app: Path, args: argparse.Namespace) -> None:
    if args.planning:
        planning(app, args.files)
    else:
        signals(app, args.depth)
        noise(app, args.files)
    cfg = load_config(app / ".dokimos/config.toml")
    path = app / ".dokimos/state.db"

    def invoke(*tail: str) -> bytes:
        command = launch + list(tail)
        event = json.dumps({"tool_name": "Bash", "tool_input": {"command": shlex.join(command)}}).encode()
        response = subprocess.check_output(  # noqa: S603 - the repo's own Guard
            [sys.executable, "-IS", str(ROOT / "hooks/guard.py")], input=event, cwd=app
        )
        if response:
            raise ValueError("Guard denied benchmark")
        return subprocess.check_output(command, cwd=app)  # noqa: S603 - command the Guard just allowed

    def report(label: str, fn: Callable[[], object], runs: int) -> None:
        print(label, runs, measure(fn, runs), flush=True)

    with closing(db.connect(path)) as conn:

        def sync() -> SyncResult:
            return sync_repos(conn, cfg.repos)

        report("first sync", sync, 1)
        with db.write(conn):
            pages = [
                r[0] for r in conn.execute("SELECT page_id FROM pages WHERE route_pattern LIKE '/view/%'")
            ]
            for i in range(args.controls):
                navigation.upsert_locator(conn, Locator(pages[i % len(pages)], f"nav{i}"))
        print(
            sync(),
            [
                (name, conn.execute(q).fetchone()[0])
                for name, q in (
                    ("nodes", "SELECT count(*) FROM code_nodes"),
                    ("edges", "SELECT count(*) FROM code_edges"),
                )
            ],
        )
        report("full", lambda: sync_repos(conn, cfg.repos, full=True), args.sync)
        report("reuse", sync, args.sync)
        leaf = app / "web/Panel.tsx"

        def change() -> None:
            leaf.write_text(leaf.read_text() + "\n")
            assert sync().parsed == 1

        report("single", change, args.sync)
        if args.files:
            group = [app / f"web/View{i}.tsx" for i in range(math.ceil(args.files / 100))]

            def batch() -> None:
                for file in group:
                    file.write_text(file.read_text() + "\n")
                assert sync().parsed == len(group)

            report("one percent", batch, args.sync)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        print("database bytes", path.stat().st_size)
        print(
            "guard paths, metadata bytes",
            tuple(
                conn.execute("""
            SELECT count(*),coalesce(sum(length(CAST(key||value AS BLOB))),0)
            FROM meta WHERE key GLOB 'knowledge:guard:*'""").fetchone()
            ),
        )

    if args.launch:
        launch = launcher(app.parent / "data", app)

    if args.planning:
        question = "details panel for a selected item"
        focus = "web:Panel.tsx#SelectedItemDetailsPanel"

        def inspect(phrase: bool) -> str:
            with db.snapshot(path) as reader:
                answer = explain(
                    reader,
                    cfg,
                    TraceQuery(
                        question if phrase else "/items",
                        kind="phrase" if phrase else "route",
                        focus=None if phrase else focus,
                    ),
                )
            assert "selected.label" in answer and "flags.showPanel" in answer and "button.onClick" in answer
            assert "partial:" not in answer, answer
            return answer

        def fresh_panel(phrase: bool) -> None:
            cmd = ("find", "--", question) if phrase else ("trace", "--focus", focus, "--", "/items")
            answer = invoke(*cmd)
            assert b"selected.label" in answer and b"partial:" not in answer, answer

        for state in ("connected", "disconnected"):
            if state == "disconnected":
                page = app / "web/Items.tsx"
                page.write_text(page.read_text().replace("<Shelf/>", ""))
                with closing(db.connect(path)) as changed:
                    assert sync_repos(changed, cfg.repos).parsed == 1
            print(state, "bytes", len(inspect(True).encode()))
            report("phrase", lambda: inspect(True), args.runs)
            report("focus", lambda: inspect(False), args.runs)
            if args.launch:
                report("hook + phrase", lambda: fresh_panel(True), args.launch)
                report("hook + focus", lambda: fresh_panel(False), args.launch)
        print("peak RSS KiB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return

    def ask(phrase: bool = True) -> str:
        with db.snapshot(path) as reader:
            output = explain(
                reader,
                cfg,
                TraceQuery(QUESTION if phrase else "/signals", kind="phrase" if phrase else "route"),
            )
            assert (
                "Focus web:Panel.tsx" if phrase else "Saved /signals"
            ) in output and "partial:" not in output, output
            if args.depth:
                assert "remote.eligible" in output
            return output

    def impact(target: str) -> int:
        with db.snapshot(path) as reader:
            result = compute_impact(reader, cfg, target)
            assert result.pages and result.visited
            return result.visited

    targets = ["SidePanel", "/signals"]
    if args.depth:
        targets.append("step0")
    if args.files > 1000:
        targets.append("Feature1000Part0")
    for target in targets:
        report(f"impact {target} visited={impact(target)}", partial(impact, target), args.runs)

    print("evidence bytes", len(ask().encode()))
    report("phrase", ask, args.runs)
    report("route", lambda: ask(False), args.runs)
    print("peak RSS KiB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if args.launch:

        def fresh() -> None:
            answer = invoke("find", "--", QUESTION)
            assert b"Focus web:Panel.tsx" in answer and b"partial:" not in answer

        report("hook + launcher", fresh, args.launch)

        def route() -> None:
            answer = invoke("trace", "--", "/signals")
            assert b"Saved /signals" in answer and b"partial:" not in answer

        report("hook + route", route, args.launch)
        for cmd in ("context", "impact"):
            print(cmd, "bytes", len(invoke(cmd, "/signals")))
        print("peak child RSS KiB", resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="p50/p95/p99 in milliseconds")
    parser.add_argument("--planning", action="store_true")
    parser.add_argument("--files", type=int, default=0)
    parser.add_argument("--controls", type=int, default=0)
    parser.add_argument("--depth", type=int, default=64)
    parser.add_argument("--runs", type=int, default=1000)
    parser.add_argument("--launch", type=int, default=0)
    parser.add_argument("--sync", type=int, default=1)
    with TemporaryDirectory() as temp:
        options = parser.parse_args()
        if options.planning and options.files not in {2000, 4400}:
            parser.error("planning needs --files 2000 or 4400")
        if options.controls and not options.files:
            parser.error("controls require files")
        app = Path(temp) / "app"
        app.mkdir()
        benchmark(app, options)


def distribution(samples: list[float]) -> dict[str, float | None]:
    values = sorted(samples)
    return {
        "n": len(values),
        **{
            f"p{p}": round(values[math.ceil(len(values) * p / 100) - 1], 3) if values else None
            for p in (50, 95, 99)
        },
    }


def baseline(runs: int = 5, clock: Callable[[], int] = time.perf_counter_ns) -> dict[str, object]:
    """Run once in a dedicated benchmark process. Audit source opens including os.open."""
    from collections import defaultdict

    from dokimos.surface.context_packet import PacketRequest, packet

    samples: dict[str, list[float]] = defaultdict(list)
    with TemporaryDirectory() as temp:
        app = Path(temp)
        signals(app, 64)
        cfg = load_config(app / ".dokimos/config.toml")
        opens = 0

        def count(event: str, args: tuple[object, ...]) -> None:
            nonlocal opens
            if event == "open" and str(args[0]).startswith(str(app) + "/web/") and args[1] in (None, "r"):
                opens += 1

        sys.addaudithook(count)

        def sample(name: str, fn: Callable[[], object]) -> None:
            start = clock()
            before = opens
            fn()
            samples[name + "_ms"].append((clock() - start) / 1e6)
            samples[name + "_web_reads"].append(opens - before)

        with closing(db.connect(app / "state.db")) as conn:

            def refresh() -> SyncResult:
                return sync_repos(conn, cfg.repos)

            sample("cold", refresh)
            leaf = app / "web/Panel.tsx"

            def lookup() -> None:
                impact = compute_impact(conn, cfg, "SidePanel")
                samples["visited"].append(impact.visited)

            for _ in range(runs):
                sample("unchanged", refresh)
                leaf.write_text(leaf.read_text() + "\n")
                sample("edit", refresh)
                sample("impact", lookup)
                samples["context_bytes"].append(
                    len(packet(app / "state.db", cfg, PacketRequest("/signals")).encode())
                )
    return {name: distribution(data) for name, data in samples.items()}
