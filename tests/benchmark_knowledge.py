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
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from dokimos.codemap.sync import sync_repos
from dokimos.codemap.trace import query
from dokimos.core.config import load_config
from dokimos.core.models import Locator
from dokimos.store import db, navigation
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
    # Same offline runtime stand-in as test_marketplace_setup. Never install packages.
    runtime = data / ("runtime-" + sha256((ROOT / "uv.lock").read_bytes()).hexdigest())
    (runtime / "bin").mkdir(parents=True)
    python = runtime / "bin/python"
    python.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + ' "$@"\n')
    python.chmod(0o700)
    (runtime / ".ready").touch()
    return [str(ROOT / "scripts/dokimos"), str(data), str(app)]


def benchmark(app: Path, args: argparse.Namespace) -> None:
    signals(app, args.depth)
    noise(app, args.files)
    cfg = load_config(app / ".dokimos/config.toml")
    path = app / ".dokimos/state.db"
    launch = launcher(app / "data", app)

    def invoke(*tail: str) -> bytes:
        command = launch + list(tail)
        event = json.dumps({"tool_name": "Bash", "tool_input": {"command": shlex.join(command)}}).encode()
        response = subprocess.check_output(  # noqa: S603
            [sys.executable, "-IS", str(ROOT / "hooks/guard.py")], input=event, cwd=app
        )
        if response:
            raise ValueError("Guard denied benchmark")
        return subprocess.check_output(command, cwd=app)  # noqa: S603

    def report(label: str, fn: Callable[[], object], runs: int) -> None:
        print(label, runs, measure(fn, runs), flush=True)

    with closing(db.connect(path)) as conn:

        def sync() -> dict[str, int]:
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
            assert sync()["parsed"] == 1

        report("single", change, args.sync)
        if args.files:
            group = [app / f"web/View{i}.tsx" for i in range(math.ceil(args.files / 100))]

            def batch() -> None:
                for file in group:
                    file.write_text(file.read_text() + "\n")
                assert sync()["parsed"] == len(group)

            report("one percent", batch, args.sync)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        print("database bytes", path.stat().st_size)

    def ask(phrase: bool = True) -> str:
        with db.snapshot(path) as reader:
            output = query(reader, cfg, time.monotonic(), QUESTION if phrase else "/signals", phrase=phrase)
            assert (
                "Focus web:Panel.tsx" if phrase else "Saved /signals"
            ) in output and "partial:" not in output, output
            if args.depth:
                assert "remote.eligible" in output
            return output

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
    parser.add_argument("--files", type=int, default=0)
    parser.add_argument("--controls", type=int, default=0)
    parser.add_argument("--depth", type=int, default=64)
    parser.add_argument("--runs", type=int, default=1000)
    parser.add_argument("--launch", type=int, default=0)
    parser.add_argument("--sync", type=int, default=1)
    with TemporaryDirectory() as temp:
        options = parser.parse_args()
        if options.controls and not options.files:
            parser.error("controls require files")
        benchmark(Path(temp), options)
