"""Each Map Lookup is answered by one module, for the CLI and the MCP map_query tool alike."""

import re
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from dokimos.codemap.sync import sync_repos
from dokimos.core.models import MapQuery
from dokimos.store import db
from dokimos.surface import build_info, cli
from dokimos.surface.map_lookup import lookup
from sample_code import workspace


@pytest.fixture
def mapped(tmp_path: Path) -> Path:
    cfg = workspace(tmp_path)
    database = tmp_path / ".dokimos/state.db"
    with closing(db.connect(database)) as conn:
        sync_repos(conn, cfg.repos)
    return database


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (MapQuery("find", target="StatusBadge"), "StatusBadge"),
        (MapQuery("trace", target="/orders"), "/orders"),
        (MapQuery("trace", setting="preview"), "preview"),
        (MapQuery("context", target="StatusBadge"), "map saved saved="),
        (MapQuery("context", target="web:Badge.tsx"), "/orders"),
        (MapQuery("impact", target="StatusBadge", top=2), "/orders"),
        (MapQuery("unresolved", source=1), "Source 1"),
    ],
)
def test_each_lookup_answers_from_the_saved_map(mapped: Path, query: MapQuery, expected: str) -> None:
    answer = lookup(mapped, query)
    assert answer.outcome == "ok", answer.text
    assert expected in answer.text


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (MapQuery("context"), "Context needs only a route, symbol or file"),
        (MapQuery("context", target=" "), "Context needs only a route, symbol or file"),
        (MapQuery("context", target="secret-42"), "Context needs only a route, symbol or file"),
        (MapQuery("context", target="web:../secret.ts"), "Context needs only a route, symbol or file"),
        (MapQuery("context", target="42"), "Context needs only a route, symbol or file"),
        (MapQuery("context", target="/orders", gaps="secret"), "Context needs only a route, symbol or file"),
        (MapQuery("context", target="/orders", top=2), "Context needs only a route, symbol or file"),
        (MapQuery("context", target="/orders", setting="x"), "Context needs only a route, symbol or file"),
        (MapQuery("find"), "Find needs a target"),
        (MapQuery("find", target="x", focus="secret"), "Find needs a target"),
        (MapQuery("find", target="x", top=3), "Find needs a target"),
        (MapQuery("find", target="x", files=True), "Find takes no source"),
        (MapQuery("trace"), "Select one trace target"),
        (MapQuery("trace", target="/orders", setting="secret"), "Select one trace target"),
        (MapQuery("trace", setting="secret", focus="secret"), "Select one trace target"),
        (MapQuery("trace", target="/orders", page=1), "Select one trace target"),
        (MapQuery("trace", cite="secret", gaps="secret"), "Select one trace target"),
        (MapQuery("trace", cite="secret", page=0), "Select one trace target"),
        (MapQuery("trace", target="/orders", source=1), "Trace takes no source"),
        (MapQuery("trace", target="/orders", top=3), "Select one trace target"),
        (MapQuery("trace", target="/orders", focus=""), "Select one trace target"),
        (MapQuery("impact", target="x", top=0), "Impact needs a target and a positive top"),
        (MapQuery("impact", top=2), "Impact needs a target and a positive top"),
        (MapQuery("impact", target="x", gaps="secret"), "Impact needs a target and a positive top"),
        (MapQuery("impact", target="x", after="secret"), "Impact takes no source"),
        (MapQuery("unresolved"), "Use a source from 1 to 3."),
        (MapQuery("unresolved", source=4), "Use a source from 1 to 3."),
        (MapQuery("unresolved", source=0), "Use a source from 1 to 3."),
        (MapQuery("unresolved", source=1, after="secret"), "only with files"),
        (MapQuery("unresolved", source=1, reason="no local target"), "only with files"),
        (MapQuery("unresolved", source=1, top=3), "Unresolved takes only source"),
        (MapQuery("unresolved", source=1, details=True), "only with files"),
        (MapQuery("unresolved", source=1, files=True, reason="secret"), "exact reason label"),
        (MapQuery("unresolved", source=1, target="secret"), "Unresolved takes only source"),
    ],
)
def test_invalid_options_are_named_without_echoing_input(
    mapped: Path, query: MapQuery, expected: str
) -> None:
    answer = lookup(mapped, query)
    assert answer.outcome == "invalid"
    assert expected in answer.text and "secret" not in answer.text


def test_checks_run_in_one_order(tmp_path: Path) -> None:
    database = tmp_path / ".dokimos/state.db"
    bad = MapQuery("trace")

    def check(expected: str, outcome: str = "failed") -> None:
        answer = lookup(database, bad)
        assert (answer.outcome, answer.text) == (outcome, expected)

    (tmp_path / "elsewhere").mkdir()
    (tmp_path / ".dokimos").symlink_to(tmp_path / "elsewhere")
    check("Use a local workspace without symbolic links.")
    (tmp_path / ".dokimos").unlink()
    (tmp_path / ".dokimos").mkdir()
    check("Run /dokimos:setup or use the launcher with 'init' first.")
    (tmp_path / ".dokimos/config.toml").write_text("[app]\nbase_url=1\n")
    assert lookup(database, bad).outcome == "failed"
    (tmp_path / ".dokimos/config.toml").write_text('[app]\nbase_url="https://app.example.test"\n')
    check("Configure source repositories before using the map.")
    workspace(tmp_path)
    check("Select one trace target. Use focus with a route or page with cite.", "invalid")
    bad = MapQuery("trace", target="/orders")
    check("No saved map. Run /dokimos:map first.")
    assert not database.exists()


# Find and Trace report the time limit as a partial answer. The others return nothing.
LOOKUPS = [
    (MapQuery("find", target="StatusBadge"), 0.25, "ok", "stopped (database time limit)"),
    (MapQuery("find", target="StatusBadge", gaps="g1"), 1.0, "ok", "stopped (database time limit)"),
    (MapQuery("trace", target="/orders"), 0.25, "ok", "stopped (database time limit)"),
    (MapQuery("trace", setting="preview"), 0.25, "ok", "stopped (database time limit)"),
    (MapQuery("context", target="/orders"), 1.0, "failed", "Context timed out."),
    (MapQuery("impact", target="StatusBadge"), 1.0, "failed", "Impact analysis timed out."),
    (MapQuery("unresolved", source=1), 0.25, "failed", "Warning lookup timed out."),
]


@pytest.mark.parametrize(("query", "seconds", "outcome", "expected"), LOOKUPS)
def test_each_lookup_reads_within_its_time_limit(
    mapped: Path,
    monkeypatch: pytest.MonkeyPatch,
    query: MapQuery,
    seconds: float,
    outcome: str,
    expected: str,
) -> None:
    real, limits = db.snapshot, []

    @contextmanager
    def expiring(path: Path, *, seconds: float = 0.25) -> Iterator[object]:
        limits.append(seconds)
        with real(path, seconds=seconds) as conn:
            conn.set_progress_handler(lambda: 1, 1)
            yield conn

    monkeypatch.setattr(db, "snapshot", expiring)
    answer = lookup(mapped, query)
    assert limits == [seconds]
    assert answer.outcome == outcome and expected in answer.text


def test_find_and_trace_identify_the_same_map_and_build_as_context(mapped: Path) -> None:
    _, version, build, *_ = build_info().split()
    context = lookup(mapped, MapQuery("context", target="/orders")).text.rsplit("\n", 1)[1]
    saved = next(field for field in context.split() if field.startswith("saved="))
    assert saved != "saved=unknown"
    for query in (MapQuery("find", target="StatusBadge"), MapQuery("trace", target="/orders")):
        body, footer = lookup(mapped, query).text.rsplit("\n", 1)
        assert f"{saved} version={version} {build}" in footer
        assert f"bytes={len(body.encode())}" in footer


def _strip_ms(text: str) -> str:
    return re.sub(r" ms=\d+(?= saved=|$)", "", text.rstrip("\n"))


@pytest.mark.parametrize(
    ("argv", "query"),
    [
        (("find", "StatusBadge"), MapQuery("find", target="StatusBadge")),
        (("trace", "--", "/orders"), MapQuery("trace", target="/orders")),
        (
            ("trace", "--focus", "StatusBadge", "--", "/orders"),
            MapQuery("trace", target="/orders", focus="StatusBadge"),
        ),
        (("trace", "--setting", "preview"), MapQuery("trace", setting="preview")),
        (("trace", "--criterion", "R1"), MapQuery("trace", criterion="R1")),
        (("impact", "StatusBadge", "--top", "2"), MapQuery("impact", target="StatusBadge", top=2)),
        (
            ("map", "unresolved", "--source", "1", "--files", "--details"),
            MapQuery("unresolved", source=1, files=True, details=True),
        ),
    ],
)
def test_cli_passes_its_options_to_the_lookup(
    mapped: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: tuple[str, ...],
    query: MapQuery,
) -> None:
    monkeypatch.chdir(mapped.parents[1])
    assert cli.main(argv=argv) == 0
    assert _strip_ms(capsys.readouterr().out) == _strip_ms(lookup(mapped, query).text)


def test_cli_keeps_its_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert cli.main(argv=["impact", "StatusBadge"]) == 1
    assert capsys.readouterr().err == "No saved map. Run /dokimos:map first.\n"
    with pytest.raises(SystemExit) as invalid:
        cli.main(argv=["trace", "--setting", "secret", "--cite", "secret"])
    assert invalid.value.code == 2
    error = capsys.readouterr().err
    assert error.startswith("usage:") and "Select one trace target" in error and "secret" not in error
    with pytest.raises(SystemExit) as invalid:
        cli.main(argv=["map", "unresolved", "--source", "4"])
    assert invalid.value.code == 2
    assert "unresolved" in (error := capsys.readouterr().err) and "Use a source from 1 to 3." in error
