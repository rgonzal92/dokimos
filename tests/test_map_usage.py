import fcntl
import os
import re
import stat
from contextlib import chdir, closing, redirect_stderr
from io import StringIO
from pathlib import Path

import pytest

from dokimos.core.report import ReportEnv, record_event
from dokimos.store import db
from dokimos.store.usage import read_usage
from dokimos.surface.cli import main
from mcp_client import launch
from sample_code import command, workspace
from test_report_interface import start


@pytest.mark.asyncio
async def test_map_usage_counts_surfaces_and_active_runs_without_query_text(tmp_path: Path) -> None:
    workspace(tmp_path)
    command(tmp_path, "map", "sync")
    work = tmp_path / ".dokimos"
    (work / "runs").mkdir(exist_ok=True)
    run = "PRIVATE-123"
    (work / "runs" / f".active-{run}").touch(mode=0o600)
    hostile = (
        "https://private.example.test",
        "sensitive@example.test",
        "token=secret-value",
        "/home/private/x",
    )
    async with launch(tmp_path) as client:
        for value in hostile:
            reply = await client.tool("map_query", mode="find", target=value)
            body, line = reply.rsplit("\n", 1)
            assert re.fullmatch(rf"usage bytes={len(body.encode())} ms=\d+", line)
    for value in hostile:
        command(tmp_path, "find", "--", value)
    for args in (
        ("trace", "/orders"),
        ("impact", "StatusBadge"),
        ("context", "--no-sync", "/orders"),
        ("map", "unresolved", "--source", "1"),
    ):
        command(tmp_path, *args)
    with chdir(tmp_path), redirect_stderr(StringIO()), pytest.raises(SystemExit, match="2"):
        main(argv=["trace", "--invalid"])
    path = work / "usage.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    raw = path.read_text()
    assert all(value not in raw for value in (*hostile, run))
    snapshot = read_usage(path, run)
    assert snapshot
    totals = snapshot["workspace"]
    assert isinstance(totals, dict)
    assert snapshot["run"] == {key: val for key, val in totals.items() if key != "cli/sync/ok"}
    assert totals["mcp/find/ok"]["count"] == 4
    assert totals["cli/find/ok"]["count"] == 4
    assert totals["cli/trace/invalid"]["count"] == 1


@pytest.mark.parametrize("storage", ["symlink", "hardlink", "busy", "readonly"])
def test_lookup_survives_unsafe_or_busy_usage_file(tmp_path: Path, storage: str) -> None:
    workspace(tmp_path)
    command(tmp_path, "map", "sync")
    work = tmp_path / ".dokimos"
    path = work / "usage.json"
    database = work / "state.db"
    target = tmp_path / "other"
    before, db_before = path.read_bytes(), database.read_bytes()
    if storage in ("symlink", "hardlink"):
        path.rename(target)
        if storage == "symlink":
            path.symlink_to(target)
        else:
            os.link(target, path)
    with closing(db.connect(database)) as conn, path.open("rb") as stream:
        conn.execute("SELECT count(*) FROM pages").fetchone()
        if storage == "busy":
            fcntl.flock(stream, fcntl.LOCK_EX)
        if storage == "readonly":
            work.chmod(0o500)
        try:
            assert "StatusBadge" in command(tmp_path, "find", "StatusBadge")
            assert path.read_bytes() == before and database.read_bytes() == db_before
        finally:
            work.chmod(0o700)


def test_map_usage_counts_a_partial_trace_deadline_separately(tmp_path: Path) -> None:
    from itertools import count

    workspace(tmp_path)
    command(tmp_path, "map", "sync")
    ticks = count(step=1)
    with chdir(tmp_path), redirect_stderr(StringIO()):
        main(argv=["trace", "--timeout", "0.25", "/orders"], clock=lambda: float(next(ticks)))
    data = read_usage(tmp_path / ".dokimos/usage.json")
    assert data and isinstance(totals := data["workspace"], dict)
    assert totals["cli/trace/timeout"]["count"] == 1


def test_full_usage_history_keeps_workspace_and_active_counters(tmp_path: Path) -> None:
    import msgspec

    workspace(tmp_path)
    command(tmp_path, "map", "sync")
    work = tmp_path / ".dokimos"
    path = work / "usage.json"
    seeded = msgspec.json.decode(path.read_bytes())
    seeded["runs"] = {f"{i:064x}": {} for i in range(14_977)}
    raw = msgspec.json.encode(seeded)
    assert 1_048_350 < len(raw) <= 1_048_576
    path.write_bytes(raw)
    (work / "runs").mkdir(exist_ok=True)
    (work / "runs/.active-current").touch(mode=0o600)
    command(tmp_path, "trace", "/orders")
    recorded = msgspec.json.decode(path.read_bytes())
    assert recorded["workspace"]["cli/trace/ok"]["count"] == 1
    assert read_usage(path, "current") == {
        "workspace": recorded["workspace"],
        "run": {"cli/trace/ok": recorded["workspace"]["cli/trace/ok"]},
    }


@pytest.mark.parametrize("ambiguous", ["multiple", "partial"])
def test_ambiguous_lookup_counts_only_for_workspace(tmp_path: Path, ambiguous: str) -> None:
    workspace(tmp_path)
    command(tmp_path, "map", "sync")
    runs = tmp_path / ".dokimos/runs"
    runs.mkdir(exist_ok=True)
    if ambiguous == "partial":
        for i in range(4095):
            (runs / str(i)).touch()
    (runs / ".active-first").touch(mode=0o600)
    command(tmp_path, "find", "StatusBadge")
    path = runs.parent / "usage.json"
    before = read_usage(path, "first")
    assert before and before["run"] != "unrecorded"
    if ambiguous == "multiple":
        (runs / ".active-second").touch(mode=0o600)
    else:
        (runs / "extra").touch()
    command(tmp_path, "find", "StatusBadge")
    after = read_usage(path, "first")
    assert after and isinstance(totals := after["workspace"], dict)
    assert totals["cli/find/ok"]["count"] == 2
    assert after["run"] == before["run"]
    assert read_usage(path, "second") == {"workspace": totals, "run": "unrecorded"}


def test_lookup_skips_an_empty_run_without_releasing_it(tmp_path: Path) -> None:
    workspace(tmp_path)
    command(tmp_path, "map", "sync")
    runs = tmp_path / ".dokimos/runs"
    runs.mkdir(mode=0o700, exist_ok=True)
    (runs / "one").mkdir(mode=0o700)
    journal = runs / "one/report.jsonl"
    marker = runs / ".active-one"
    journal.touch(mode=0o600)
    marker.touch(mode=0o600)
    assert "StatusBadge" in command(tmp_path, "find", "StatusBadge")
    data = read_usage(runs.parent / "usage.json", "one")
    assert data and isinstance(totals := data["workspace"], dict)
    assert totals["cli/find/ok"]["count"] == 1 and data["run"] == "unrecorded"
    assert marker.exists() and journal.read_bytes() == b""
    record_event("live", start(), env=ReportEnv(workspace=tmp_path))
    command(tmp_path, "find", "StatusBadge")
    data = read_usage(runs.parent / "usage.json", "live")
    assert data and isinstance(credited := data["run"], dict)
    assert credited["cli/find/ok"]["count"] == 1


def test_lookup_skips_an_oversized_journal(tmp_path: Path) -> None:
    workspace(tmp_path)
    command(tmp_path, "map", "sync")
    env = ReportEnv(workspace=tmp_path)
    record_event("large", start(), env=env)
    with (env.runs / "large/report.jsonl").open("ab") as journal:
        journal.truncate(4 * 1024 * 1024 + 1)
    command(tmp_path, "find", "StatusBadge")
    data = read_usage(env.runs.parent / "usage.json", "large")
    assert data and isinstance(totals := data["workspace"], dict)
    assert totals["cli/find/ok"]["count"] == 1 and data["run"] == "unrecorded"
