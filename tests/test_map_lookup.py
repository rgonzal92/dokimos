"""Each Map Lookup is answered by one module, for the CLI and the MCP map_query tool alike."""

import math
import re
from collections.abc import Callable
from contextlib import closing
from itertools import chain, count, repeat
from pathlib import Path

import msgspec
import pytest
from blake3 import blake3

from dokimos.codemap.sync import sync_repos
from dokimos.core.config import load_config
from dokimos.core.models import MapQuery
from dokimos.store import db
from dokimos.surface import build_info, cli
from dokimos.surface.map_lookup import Answer
from sample_code import command, grow_chain, launch, lookup, still, workspace


@pytest.fixture(scope="module")
def mapped(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("mapped")
    cfg = workspace(root)
    database = root / ".dokimos/state.db"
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
        (MapQuery("impact", target="   "), "Impact needs a target"),
        (MapQuery("impact", target="x", top=0), "Impact needs a target and a positive top"),
        (MapQuery("impact", top=2), "Impact needs a target and a positive top"),
        (MapQuery("impact", target="x", gaps="secret"), "Impact needs a target and a positive top"),
        (MapQuery("unresolved"), "Use a source from 1 to 3."),
        (MapQuery("unresolved", source=4), "Use a source from 1 to 3."),
        (MapQuery("unresolved", source=0), "Use a source from 1 to 3."),
        (MapQuery("unresolved", source=1, after="secret"), "only with files"),
        (MapQuery("unresolved", source=1, reason="no local target"), "only with files"),
        (MapQuery("unresolved", source=1, top=3), "Unresolved takes only source"),
        (MapQuery("unresolved", source=1, details=True), "only with files"),
        (MapQuery("unresolved", source=1, files=True, reason="secret"), "exact reason label"),
        (MapQuery("unresolved", source=1, target="secret"), "Unresolved takes only source"),
        (MapQuery("find", target="x", timeout=0.249), "Use a timeout from 0.25 to 5.0 seconds."),
        (MapQuery("trace", target="/orders", timeout=5.001), "Use a timeout from 0.25 to 5.0 seconds."),
        (MapQuery("trace", target="/orders", timeout=math.nan), "Use a timeout from 0.25 to 5.0 seconds."),
        (MapQuery("trace", target="/orders", timeout=math.inf), "Use a timeout from 0.25 to 5.0 seconds."),
        (MapQuery("find", target="x", max_nodes=99), "Use a node limit from 100 to 50000."),
        (MapQuery("trace", cite="secret", max_nodes=50001), "Use a node limit from 100 to 50000."),
        (MapQuery("context", target="/orders", timeout=1.0), "Only find and trace take"),
        (MapQuery("impact", target="x", max_nodes=9000), "Only find and trace take"),
        (MapQuery("unresolved", source=1, timeout=1.0), "Only find and trace take"),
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


def _elapsed(seconds: float) -> Callable[[], float]:
    """Read zero while a lookup sets its two deadlines, then the elapsed time on every later read."""
    return chain((0.0, 0.0), repeat(seconds)).__next__


@pytest.fixture(scope="module")
def crowded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Map enough pages that each lookup reads for longer than SQLite waits before checking its deadline."""
    root = tmp_path_factory.mktemp("crowded")
    cfg = workspace(root)
    for i in range(200):
        (root / f"web/Extra{i}.tsx").write_text(
            f'import {{StatusBadge}} from "./Badge"\nexport function Extra{i}(){{return <StatusBadge/>}}\n'
            f'const r=<Route path="/extra{i}" element={{<Extra{i}/>}}/>; import(a+b)'
        )
    database = root / ".dokimos/state.db"
    with closing(db.connect(database)) as conn:
        sync_repos(conn, cfg.repos)
    return database


@pytest.mark.parametrize(("query", "seconds", "outcome", "expected"), LOOKUPS)
def test_each_lookup_reads_within_its_time_limit(
    crowded: Path, query: MapQuery, seconds: float, outcome: str, expected: str
) -> None:
    finished = lookup(crowded, query, clock=_elapsed(seconds))
    assert finished.outcome == "ok"
    assert "deadline" not in finished.text and "time limit" not in finished.text
    stopped = lookup(crowded, query, clock=_elapsed(seconds + 0.001))
    assert stopped.outcome == outcome and expected in stopped.text


@pytest.mark.parametrize(
    ("query", "seconds"),
    [
        (MapQuery("find", target="StatusBadge", timeout=2.5), 2.5),
        (MapQuery("trace", target="/orders", timeout=5.0), 5.0),
        (MapQuery("trace", setting="preview", timeout=2.5), 2.5),
        (MapQuery("find", target="StatusBadge", gaps="g1", timeout=2.5), 2.5),
        # A gap list keeps the second it needs to rebuild, even when the first lookup asked for less.
        (MapQuery("find", target="StatusBadge", gaps="g1", timeout=0.5), 1.0),
    ],
)
def test_a_chosen_timeout_moves_both_deadlines(
    crowded: Path, mapped: Path, query: MapQuery, seconds: float
) -> None:
    """A crowded map stops inside SQLite and a small one between reads, so check each deadline."""
    finished = lookup(crowded, query, clock=_elapsed(seconds))
    assert "deadline" not in finished.text and "time limit" not in finished.text
    stopped = lookup(crowded, query, clock=_elapsed(seconds + 0.001))
    assert "stopped (database time limit)" in stopped.text
    if query.gaps:
        first = lookup(mapped, MapQuery("find", target="StatusBadge"), clock=_elapsed(9))
        query = msgspec.structs.replace(query, gaps=first.text.split("--gaps ")[1].split()[0])
    stopped = lookup(mapped, query, clock=_elapsed(seconds + 0.001))
    assert f"stopped ({seconds * 1000:.0f} ms deadline)" in stopped.text


@pytest.fixture(scope="module")
def long_chain(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Put 9,000 components behind one Page, each linked to the next few, so links outnumber 32,000."""
    root = tmp_path_factory.mktemp("long_chain")
    cfg = workspace(root)
    database = root / ".dokimos/state.db"
    with closing(db.connect(database)) as conn:
        sync_repos(conn, cfg.repos)
    grow_chain(database, links=4)
    return database


def test_higher_limits_complete_a_large_graph(long_chain: Path) -> None:
    root = long_chain.parents[1]
    small = lookup(long_chain, MapQuery("trace", target="/other")).text
    assert "(nodes 8001 > 8000)" in small and "Nodes visited: 8001. Elapsed: 0 ms." in small, small
    options = ("--timeout", "5", "--max-nodes", "12000")
    query = MapQuery("trace", target="/other", timeout=5.0, max_nodes=12000)
    for full in (lookup(long_chain, query).text, command(root, "trace", *options, "--", "/other")):
        assert "Indexed evidence, 9002 definitions" in full and "stopped (" not in full, full
    capped = lookup(long_chain, msgspec.structs.replace(query, max_nodes=100)).text
    assert "(nodes 101 > 100)" in capped and "Nodes visited: 101." in capped, capped


@pytest.mark.parametrize(
    "query",
    [MapQuery("find", target="Link 8999"), MapQuery("trace", target="/other", focus="Link8999")],
)
def test_higher_limits_leave_time_to_finish(long_chain: Path, query: MapQuery) -> None:
    """Charge each clock read 50 microseconds, because SQLite reads it once per 1,000 steps."""
    ticks = count()
    query = msgspec.structs.replace(query, timeout=5.0, max_nodes=12000)
    full = lookup(long_chain, query, clock=lambda: next(ticks) * 0.00005).text
    assert "Indexed evidence, 9002 definitions" in full and "stopped (" not in full, full


def test_printed_continuations_keep_the_chosen_limits(long_chain: Path) -> None:
    root = long_chain.parents[1]
    for name in ("web", "api", "specs"):
        (root / name).rename(root / f"{name}-away")
    query = MapQuery("find", target="Link 8999", timeout=2.0, max_nodes=8500)
    first = lookup(long_chain, query, clock=_elapsed(0.1)).text
    assert "Elapsed: 100 ms." in first and "Source 3" not in first, first
    options = first.split("Repeat with ")[1].splitlines()[0].split()
    assert options[2:] == ["--timeout", "2.0", "--max-nodes", "8500"]
    # The second run takes a different time, which must not look like a changed gap list.
    again = lookup(long_chain, msgspec.structs.replace(query, gaps=options[1]), clock=_elapsed(0.2)).text
    assert "Source 3" in again and "Elapsed: 200 ms." in again, again
    assert "Source 3" in command(root, "find", *options, "--", "Link 8999")
    late = lookup(long_chain, query, clock=_elapsed(3)).text
    restart = late.split("Restart the gap list with ")[1].splitlines()[0].split()
    assert restart[2:] == options[2:]
    assert "Gap list restarted" in command(root, "find", *restart, "--", "Link 8999")
    plain = lookup(long_chain, MapQuery("find", target="Link 8999")).text
    assert "Repeat with --gaps" in plain and "--timeout" not in plain and "--max-nodes" not in plain


def test_proof_pages_keep_the_chosen_limits(long_chain: Path) -> None:
    root = long_chain.parents[1]
    options = ["--timeout", "2.0", "--max-nodes", "12000"]
    trace = command(root, "trace", *options, "--", "/other")
    cite = ("trace", "--cite", trace.split("Proof --cite ")[1].split()[0])
    first = command(root, *cite, *options)
    page = first.split("Repeat with ")[1].split(" · ")[0].split()
    assert page == ["--page", "2", *options], first
    assert "Proof 2/" in command(root, *cite, *page)


def test_find_and_trace_stop_between_short_reads(mapped: Path) -> None:
    """Each read of a small map ends before SQLite checks its deadline, so the lookup checks its own."""
    trace = MapQuery("trace", target="/orders")
    cursor = lookup(mapped, trace).text.split("--gaps ")[1].split()[0]
    for query, seconds in (
        (MapQuery("find", target="StatusBadge"), 0.25),
        (trace, 0.25),
        (msgspec.structs.replace(trace, gaps=cursor), 1.0),
    ):
        finished = lookup(mapped, query, clock=_elapsed(seconds))
        assert finished.outcome == "ok" and "deadline" not in finished.text
        stopped = lookup(mapped, query, clock=_elapsed(seconds + 0.001))
        assert stopped.outcome == "ok"
        assert f"stopped ({seconds * 1000:.0f} ms deadline). Paths remaining unknown" in stopped.text


def test_real_commands_answer_in_full_or_say_they_stopped(mapped: Path) -> None:
    """Accept a stopped lookup, because the real commands keep the real time limit."""
    for argv, stop in (
        (("find", "StatusBadge"), "stopped ("),
        (("trace", "/orders"), "stopped ("),
        (("impact", "StatusBadge"), "Gap: Impact analysis timed out."),
        (("map", "unresolved", "--source", "1"), "Gap: Warning lookup timed out."),
    ):
        root = mapped.parents[1]
        result = launch(root, *argv)
        answer = result.stdout + result.stderr
        if stop not in answer:
            assert result.returncode == 0 and _strip_ms(answer) == _strip_ms(command(root, *argv))
        else:
            assert "emaining unknown" in answer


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
    assert cli.main(argv=argv, clock=still) == 0
    assert _strip_ms(capsys.readouterr().out) == _strip_ms(lookup(mapped, query).text)


@pytest.mark.parametrize(
    ("option", "value", "expected"),
    [
        *(("--timeout", v, "Use a timeout from 0.25 to 5.0") for v in ("9.87", "nan", "inf", "-9", "secret")),
        *(("--max-nodes", v, "Use a node limit from 100 to 50000") for v in ("98765", "9e3", "-9", "secret")),
    ],
)
def test_cli_rejects_unusable_limits_without_repeating_them(
    mapped: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    option: str,
    value: str,
    expected: str,
) -> None:
    monkeypatch.chdir(mapped.parents[1])
    for argv in (("find", option, value, "--", "Badge"), ("trace", option, value, "--", "/orders")):
        with pytest.raises(SystemExit) as invalid:
            cli.main(argv=argv, clock=still)
        error = capsys.readouterr().err
        assert invalid.value.code == 2 and expected in error and value not in error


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


def test_impact_continues_only_the_omitted_threshold_reader(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    routes = "".join(f'<Route path="/a{i}" element={{<List threshold={{limit}}/>}}/>' for i in range(10))
    (tmp_path / "web/Reader.tsx").write_text(f"""function readThreshold(){{return 5}}
function List({{threshold}}){{return <i>{{threshold}}</i>}}
function Activity({{threshold}}){{return <span>{{threshold}}</span>}}
function App(){{
  const limit = readThreshold()
  return <Routes>{routes}
    <Route path="/activity" element={{<Activity threshold={{limit}}/>}}/>
  </Routes>
}}""")
    database = tmp_path / ".dokimos/state.db"
    with closing(db.connect(database)) as conn:
        sync_repos(conn, cfg.repos)
    question = MapQuery("impact", target="readThreshold")
    first = lookup(database, question).text
    assert re.findall(r"(?m)^(/\S+)", first) == [f"/a{i}" for i in range(10)]
    assert "affected Pages not shown (1)" in first
    cursor = first.split("--after ")[1].split()[0]
    next_page = MapQuery("impact", target="readThreshold", after=cursor)
    second = lookup(database, next_page).text
    assert re.findall(r"(?m)^(/\S+)", second) == ["/activity"], second
    assert (
        "readThreshold → limit (web:Reader.tsx:5) → Activity.threshold (web:Reader.tsx:7) "
        "→ displays threshold (web:Reader.tsx:3)" in second
    )
    assert "--after" not in second and lookup(database, question).text == first
    assert lookup(database, MapQuery("impact", target="List", after=cursor)).outcome != "ok"


def test_impact_keeps_continuations_scoped_before_restarting_on_change(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    mapped = tmp_path / ".dokimos/state.db"
    with closing(db.connect(mapped)) as conn:
        sync_repos(conn, cfg.repos)

    def ask(*, after: str | None = None, target: str = "StatusBadge", top: int = 1) -> Answer:
        return lookup(mapped, MapQuery("impact", target=target, top=top, after=after))

    first = ask()
    cursor = first.text.split("--after ")[1].split()[0]
    assert "/invoices" in first.text
    second = ask(after=cursor)
    assert "/orders" in second.text and "component Invoices" not in second.text
    assert second == ask(after=cursor, target="  StatusBadge  ")
    assert second == ask(after=cursor)
    other = mapped.parents[1] / "copy/.dokimos"
    other.mkdir(parents=True)
    clone = other / "state.db"
    with db.snapshot(mapped) as source_db, closing(db.connect(clone)) as dest:
        source_db.backup(dest)
    other.joinpath("config.toml").write_bytes(mapped.with_name("config.toml").read_bytes())
    assert lookup(clone, MapQuery("impact", target="StatusBadge", top=1, after=cursor)).outcome != "ok"
    config = mapped.with_name("config.toml")
    original = config.read_text()
    config.write_text(original.replace("app.example", "another.example"))
    assert ask(after=cursor).outcome != "ok"
    config.write_text(original)
    with closing(db.connect(mapped)) as conn:
        conn.execute("UPDATE pages SET churn_30d=99 WHERE route_pattern='/orders'")
        conn.commit()
        assert ask(after=cursor).outcome != "ok"
        root = mapped.parents[1]
        source = root / "web/Orders.tsx"
        source.write_text("export function Orders(){return null}")
        assert "/orders" in ask().text
        sync_repos(conn, load_config(config).repos)
    for bad in ("secret", cursor[:-1] + "2", cursor.replace(cursor[0], "x", 1), cursor + "1"):
        assert ask(after=bad).outcome != "ok"
    assert ask(after=cursor, target="Badge").outcome != "ok"
    assert ask(after=cursor, top=2).outcome != "ok"
    restarted = ask(after=cursor)
    assert restarted.outcome == "ok" and "Generation changed" in restarted.text
    assert "/invoices" in restarted.text and "/orders" not in restarted.text


def test_proof_paging_keeps_the_last_binding_when_ten_lines_exceed_the_byte_limit(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    component = "Screen" + "明" * 85
    props = [f"amount{i}" for i in range(9)]
    (tmp_path / "web/Details.tsx").write_text(
        f"function {component}({{{','.join(props)}}}){{return <section>"
        + "".join(f"<b>{{{prop}}}</b>" for prop in props)
        + f'</section>}}\nconst r=<Route path="/detail" element={{<{component}/>}}/>'
    )
    database = tmp_path / ".dokimos/state.db"
    with closing(db.connect(database)) as conn:
        sync_repos(conn, cfg.repos)
    trace = lookup(database, MapQuery("trace", target="/detail", focus=component)).text
    citation = trace.split("Proof --cite ")[1].splitlines()[0]
    source = tmp_path / "web/Details.tsx"
    digest = blake3(source.read_bytes()).hexdigest()
    source.rename(source.with_name("Moved.tsx"))
    first = lookup(database, MapQuery("trace", cite=citation, page=1)).text
    assert "Proof 1/2" in first and "lines omitted" not in first, first
    second = lookup(database, MapQuery("trace", cite=citation, page=2)).text
    assert "Proof 2/2" in second and "lines omitted" not in second
    for reply in (first, second):
        assert f"cited source digest {digest}" in reply
    assert "displays amount8" not in first and "displays amount8" in second
    for prop in props:
        assert (first + second).count("displays " + prop) == 1
    assert max(len(text.encode()) for text in (first, second)) < 3000


def test_byte_limited_impact_continues_after_last_complete_page(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    routes = [f"/view{i:02}-" + "明" * 120 for i in range(90)]
    (tmp_path / "web/Wide.tsx").write_text(
        "function Reader(){return <b/>}\n"
        + "".join(
            f'const r{i}=<Route path="{route}" element={{<Reader/>}}/>\n' for i, route in enumerate(routes)
        )
    )
    database = tmp_path / ".dokimos/state.db"
    with closing(db.connect(database)) as conn:
        sync_repos(conn, cfg.repos)
    answers = []
    cursor = None
    for _ in range(2):
        result = lookup(database, MapQuery("impact", target="Reader", top=90, after=cursor))
        assert result.outcome == "ok"
        assert len(result.text.encode()) < 30000
        answers.extend(re.findall(r"(?m)^(/\S+)", result.text))
        if not cursor:
            assert f"affected Pages not shown ({90 - len(answers)})" in result.text
            cursor = result.text.split("--after ")[1].split()[0]
        else:
            assert "--after" not in result.text
    assert answers == routes
