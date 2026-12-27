"""Exercise the redacted audit through the public CLI against local files."""

import json
import sqlite3
from contextlib import chdir, closing
from hashlib import sha256
from pathlib import Path
from typing import Any

import msgspec
import pytest

from dokimos.core.api import ApiCheck
from dokimos.core.plan import CoverageLedger
from dokimos.core.report import Assessment, Batch, ReportEnv, record_event
from dokimos.store import db
from dokimos.surface.cli import main
from recorded_checks import clock, run_check
from sample_code import command, workspace
from test_report_interface import NOW, checked, decision, install, opened, start

HOST = "private-corp.invalid"
PAGE = "/private-billing"
TICKET = "SECRETWORK-986"
EMAIL = "operator@private-corp.invalid"
PRIVATE_TEXT = "secret-fixture-value"
IDENTITY = "Unpublished feature label"
HASH = "f" * 64


def _audit(root: Path, capsys: pytest.CaptureFixture[str], *args: str) -> dict[str, Any]:
    with chdir(root):
        assert main(argv=["audit", "--detail", *args]) == 0
    result = capsys.readouterr()
    assert not result.err
    assert all(text not in result.out for text in (HOST, PAGE, TICKET, EMAIL, PRIVATE_TEXT, IDENTITY, HASH))
    assert len(result.out.splitlines()) == 1
    return msgspec.json.decode(result.out, type=dict[str, Any])


def test_audit_detail_setup_only_and_symlink(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workspace(tmp_path)
    local = tmp_path / ".dokimos"
    config = local / "config.toml"
    before = config.read_bytes()
    setup = _audit(tmp_path, capsys)
    assert setup["latest_run"]["status"] == "none"
    assert setup["usage"] == "unrecorded"
    assert _audit(tmp_path, capsys, "--run", "missing")["latest_run"]["status"] == "missing"
    assert setup["database"]["status"] == "missing"
    assert not (local / "runs").exists()
    assert config.read_bytes() == before
    target = tmp_path / "private-database"
    target.write_text(HOST)
    (local / "state.db").symlink_to(target)
    assert _audit(tmp_path, capsys)["database"]["status"] == "unsafe"
    assert target.read_text() == HOST


@pytest.mark.parametrize("unselected_api", [False, True])
def test_audit_counts_ui_batches_independently_of_unselected_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], unselected_api: bool
) -> None:
    workspace(tmp_path)
    env = msgspec.structs.replace(clock(NOW), workspace=tmp_path)
    opening = msgspec.structs.replace(start(), command="run")
    if unselected_api:
        api = ApiCheck("PATCH", "/orders/:id", 201)
        opening.cases.append(msgspec.structs.replace(opening.cases[0], id="X", api=api))
    record_event("trial", opening, env=env)
    record_event("trial", decision(), env=env)
    batch = ""
    for _ in range(4):
        batch = record_event("trial", Batch("C1", 1, "A", "item1"), env=env).batch
        run_check(batch, "C1", "/orders", env)
    record_event("trial", Assessment("C1", 1, batch, "Tax shown", "match", True), env=env)

    run = _audit(tmp_path, capsys, "--run", "trial")["latest_run"]
    assert run["observations"] == {"ok": 4}
    assert run["assessments"] == {"PASS": 1}
    assert run["checks"] == {"ui/ok": 4}
    assert _audit(tmp_path, capsys)["latest_run"] == run


@pytest.mark.parametrize("op,error,completed", [("wait", "wait_timeout", 0), ("click", "execution", 1)])
def test_audit_counts_a_failed_ui_batch_once_and_skips_unreached_checks_in_older_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], op: str, error: str, completed: int
) -> None:
    workspace(tmp_path)
    wait = checked("C1", 1, "1" * 12)[:-1]
    wait[-2].update(ops=["wait"])
    failed = checked("C2", 1, "2" * 12)[:-1]
    failed[-2].update(ops=["check"] * (completed + 1))
    failed[-1].update(completed=completed, error="check_failed")
    interrupted = checked("C3", 1, "3" * 12)[:-1]
    interrupted[-2].update(ops=[op, "check"])
    interrupted[-1].update(completed=0, error=error)
    install(ReportEnv(workspace=tmp_path), opened("C1", "C2", "C3"), *wait, *failed, *interrupted)

    run = _audit(tmp_path, capsys)["latest_run"]
    assert run["observations"] == {"ok": 1, "check_failed": 1, error: 1}
    assert run["checks"] == {"ui/check_failed": 1}


def _map(root: Path) -> bytes:
    command(root, "map", "sync")
    local = root / ".dokimos"
    database = local / "state.db"
    with closing(db.connect(database)) as conn, db.write(conn):
        page = conn.execute("INSERT INTO pages(route_pattern,frame_chain) VALUES (?,?)", (PAGE, IDENTITY))
        conn.execute("INSERT INTO route_samples VALUES (?,?,'browser',1)", (PAGE, PAGE))
        conn.execute(
            "INSERT INTO locator_cache(page_id,intent,hit_count,updated_ms) VALUES (?,?,3,1)",
            (page.lastrowid, IDENTITY),
        )
        db.put(conn, f"source:locator:{page.lastrowid}:private", PRIVATE_TEXT)
        db.put(
            conn,
            "source:aliases",
            json.dumps([["web", PAGE, "target excluded"], ["api", HOST, PRIVATE_TEXT]]),
        )
    return database.read_bytes()


def _private_inputs(root: Path) -> None:
    local = root / ".dokimos"
    (local / "config.toml").write_text(f'[app]\nbase_url="https://{HOST}"\n[jira]\nproject_key="{TICKET}"\n')
    plans = local / "plans"
    plans.mkdir(mode=0o700)
    plan = plans / f"{TICKET}.plan.json"
    ledger = CoverageLedger(
        TICKET, TICKET, PAGE, PRIVATE_TEXT, final=True, notes=(EMAIL,), run_ids=("trial", TICKET)
    )
    plan.touch(mode=0o600)
    plan.write_bytes(msgspec.json.encode(ledger))
    usage = local / "usage.json"
    usage.touch(mode=0o600)
    counter = dict(count=1, total_bytes=100, total_ms=5, max_ms=5)
    usage.write_text(
        json.dumps(
            {
                "workspace": {"cli/trace/ok": counter},
                "runs": {
                    sha256(b"trial").hexdigest(): {"cli/trace/ok": counter},
                    sha256(TICKET.encode()).hexdigest(): {"cli/trace/ok": counter},
                },
            }
        )
    )
    grants = Path.home() / ".local/share/dokimos"
    grants.mkdir(mode=0o700, parents=True)
    jira = grants / "jira.allow"
    jira.touch(mode=0o600)
    jira.write_text(HASH + "\n")
    console = grants / "console.allow"
    console.touch(mode=0o600)
    console.write_text(EMAIL)


def _journal(root: Path) -> None:
    first = checked("C1", 1, "1" * 12, incomplete_requests=2)[:-1]
    first[-1].update(
        error="wait_timeout",
        diagnostics=[
            {
                "kind": "console",
                "phase": "step 1",
                "message": PRIVATE_TEXT,
                "path": PAGE,
            },
            {"kind": HOST, "reason": EMAIL, "phase": TICKET},
        ],
    )
    second = checked("C2", 1, "2" * 12)[:-1]
    second[-1].update(completed=0, error="preflight")
    pending = checked("C3", 1, "3" * 12)[:-2]
    install(ReportEnv(workspace=root), opened("C1", "C2", "C3", ticket=TICKET), *first, *second, *pending)
    raw = root / ".dokimos/runs/trial/console-raw.jsonl"
    raw.touch(mode=0o600)
    raw.write_text(json.dumps({"batch": "b.1", "text": f"{PRIVATE_TEXT} {EMAIL} {HOST}"}) + "\n")


def test_audit_detail_counts_without_disclosing_workspace_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace(tmp_path)
    before = _map(tmp_path)
    _private_inputs(tmp_path)
    _journal(tmp_path)
    audit = _audit(tmp_path, capsys, "--run", "trial")
    assert audit["database"]["status"] == "readable"
    counts = audit["database"]["counts"]
    assert counts["stored_pages"] == counts["declared_pages"] + 1
    assert counts["browser_samples"] == counts["reused_locators"] == counts["browser_verified_locators"] == 1
    assert counts["source_seeded_locators"] > 0 and counts["existing_tests"] > 0
    assert audit["database"]["warnings"]["alias"] == {"other": 1, "target excluded": 1}
    assert audit["plans"]["saved"] == audit["plans"]["finalized"] == audit["plans"]["multi_run"] == 1
    assert audit["plans"]["linked_runs"] == 2
    assert audit["usage"]["run"]["cli/trace/ok"]["count"] == 1
    run = audit["latest_run"]
    assert run["observations"] == {"wait_timeout": 1, "preflight": 1}
    assert run["counts"]["incomplete_requests"] == 2
    assert run["diagnostics"] == {"console/none/step": 1, "other/other/other": 1}
    assert run["steps_completed"] == 1 and run["steps_sent"] == 3
    assert audit["grants"] == {
        "jira.allow": {"status": "readable", "entries": 1},
        "console.allow": {"status": "invalid", "entries": 0},
    }
    assert audit["workspace"]["browser"]["keep_raw_console"] is False
    assert _audit(tmp_path, capsys) == audit
    assert (tmp_path / ".dokimos/state.db").read_bytes() == before


def test_audit_detail_filters_non_integer_values_in_a_loose_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace(tmp_path)
    _map(tmp_path)
    path = tmp_path / ".dokimos/state.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        for table in ("repos", "indexed_files", "locator_cache"):
            conn.execute(f"CREATE TABLE loose AS SELECT * FROM {table}")  # noqa: S608 - fixed fixture tables
            conn.execute(f"DROP TABLE {table}")
            conn.execute(f"ALTER TABLE loose RENAME TO {table}")
        conn.execute("UPDATE repos SET last_synced_ms=?", (PRIVATE_TEXT,))
        conn.execute("UPDATE indexed_files SET last_synced_ms=?", (PRIVATE_TEXT.encode(),))
        conn.execute("UPDATE indexed_files SET last_synced_ms=123 WHERE rowid=1")
        conn.execute(
            "UPDATE locator_cache SET hit_count=?,heal_count=?,a11y_regressed=-1",
            (PRIVATE_TEXT.encode(), PRIVATE_TEXT),
        )
        db.put(conn, "spec_tests:malformed", "[999999999999999999999999,[]]")
    counts = _audit(tmp_path, capsys)["database"]["counts"]
    assert counts["last_synced_ms"] == 123
    assert counts["heal_count"] == counts["browser_verified_locators"] == counts["a11y_regressed"] == 0
    assert all(type(value) is int and value >= 0 for value in counts.values())


def test_audit_detail_explains_partial_directory_scans(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace(tmp_path)
    local = tmp_path / ".dokimos"
    runs, plans = local / "runs", local / "plans"
    runs.mkdir(mode=0o700)
    plans.mkdir(mode=0o700)
    for index in range(4097):
        (runs / f"run-{index}").touch()
    for index in range(129):
        (plans / f"plan-{index}.plan.json").touch(mode=0o600)
    (tmp_path / "linked-config").hardlink_to(local / "config.toml")
    snapshot = _audit(tmp_path, capsys)
    assert snapshot["latest_run"]["status"] == "partial"
    assert snapshot["plans"]["partial"] is True
    assert snapshot["plans"]["unreadable"] == 128
    assert snapshot["workspace"]["status"] == "unsafe"
