"""A confirmed Finding follows the same Page as the browser and map lookups."""

from contextlib import closing
from pathlib import Path

import pytest

from dokimos.store import db, navigation
from dokimos.surface import cli
from sample_code import command, workspace


def save(root: Path, path: str, symptom: str) -> str:
    return command(
        root, "finding", "add", "--route", path, "--title", "Save failed", "--symptom", symptom
    ).strip()


def test_fixed_steps_stay_separate(tmp_path: Path) -> None:
    workspace(tmp_path)
    (tmp_path / "web/Steps.tsx").write_text("""
        function One(){return null}
        function Two(){return null}
        function Other(){return null}
        const routes = [{path:'/step/1',Component:One},{path:'/step/2',Component:Two},
                        {path:'/step/:number',Component:Other}]
    """)
    command(tmp_path, "map", "sync")
    first = save(tmp_path, "/step/1", "First lost")
    second = save(tmp_path, "/step/2", "Second lost")
    record = save(tmp_path, "/step/9", "Record lost")
    assert len({first, second, record}) == 3
    command(tmp_path, "map", "sync", "--full")
    assert "First lost" in command(tmp_path, "finding", "show", first)
    assert "Second lost" in command(tmp_path, "finding", "show", second)
    assert "/step/:id" not in command(tmp_path, "impact", "/step/1")
    packet = command(tmp_path, "context", "/step/1")
    assert first in packet and second not in packet and record not in packet


def test_text_ids_share_one_page(tmp_path: Path) -> None:
    workspace(tmp_path)
    (tmp_path / "web/Details.tsx").write_text("""
        function Details(){return null}
        const routes = [{path:'/orders/:order',Component:Details}]
    """)
    command(tmp_path, "map", "sync")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        assert navigation.mapped_route(conn, "https://app.example.test/orders/alpha") == "/orders/:id"
    first = save(tmp_path, "/orders/alpha", "First lost")
    assert first == save(tmp_path, "https://app.example.test/orders/bravo?key=7", "Second lost")
    command(tmp_path, "map", "sync", "--full")
    assert "Second lost" in command(tmp_path, "finding", "show", first)
    assert "Saved /orders/:id" in command(tmp_path, "trace", "/orders/charlie")
    assert "/orders/:id" in command(tmp_path, "impact", "/orders/charlie")
    assert first in command(tmp_path, "context", "/orders/charlie")


def test_competing_patterns_keep_each_finding_without_a_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace(tmp_path)
    (tmp_path / "web/Choices.tsx").write_text("""
        function One(){return null}
        function Two(){return null}
        const routes = [{path:'/area/:zone/2',Component:One},{path:'/area/1/:record',Component:Two}]
    """)
    command(tmp_path, "map", "sync")
    monkeypatch.chdir(tmp_path)
    path = "/area/1/2"
    ids = set()
    for symptom in ("Timeout", "Spinner"):
        assert (
            cli.main(argv=["finding", "add", "--route", path, "--title", "Save failed", "--symptom", symptom])
            == 0
        )
        result = capsys.readouterr()
        assert "Page unknown" in result.err
        ids.add(result.out.strip())
    assert len(ids) == 2
    command(tmp_path, "map", "sync", "--full")
    for key in ids:
        assert "Page unknown" in command(tmp_path, "finding", "show", key)
        assert key in command(tmp_path, "finding", "list", "--search", "Save")
    for pattern in ("/area/:id/2", "/area/1/:id"):
        assert "Save failed" not in command(tmp_path, "context", pattern)
    for action in ("impact", "trace", "context"):
        assert "Page unknown" in command(tmp_path, action, path)


def test_uncertain_history_survives_new_confirmed_records(tmp_path: Path) -> None:
    workspace(tmp_path)
    old = save(tmp_path, "/step/1", "Historical symptom")
    tab = save(tmp_path, "/step/1#tab", "Tab symptom")
    (tmp_path / "web/Numbers.tsx").write_text("""
        function Fixed(){return null}
        function Record(){return null}
        const routes = [{path:'/step/1',Component:Fixed},{path:'/step/:number',Component:Record}]
    """)
    command(tmp_path, "map", "sync", "--full")
    assert "Page unknown" in command(tmp_path, "finding", "show", old)
    assert "Page unknown" in command(tmp_path, "finding", "show", tab)
    tab_record = save(tmp_path, "/step/4#tab", "New record tab")
    assert tab_record != tab and tab_record == save(tmp_path, "/step/5#tab", "Repeated")
    record = save(tmp_path, "/step/7", "New record")
    assert record != old and record == save(tmp_path, "/step/8", "Next record")
    fixed = save(tmp_path, "/step/1", "New step")
    command(tmp_path, "map", "sync", "--full")
    assert "Historical symptom" in command(tmp_path, "finding", "show", old)
    search = command(tmp_path, "finding", "list", "--search", "Historical")
    assert old in search and "Page unknown" in search
    for path, current in (("/step/1", fixed), ("/step/7", record)):
        packet = command(tmp_path, "context", path)
        assert old not in packet and current in packet
    (tmp_path / "web/Numbers.tsx").write_text("""
        function Record(){return null}
        const routes = [{path:'/step/:number',Component:Record}]
    """)
    command(tmp_path, "map", "sync", "--full")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        db.validate_map(conn)
    assert record == save(tmp_path, "/step/3", "After update")
    assert "Historical symptom" in command(tmp_path, "finding", "show", old)


def test_optional_pattern_and_distinct_fragments(tmp_path: Path) -> None:
    workspace(tmp_path)
    (tmp_path / "web/Optional.tsx").write_text("""
        function Detail(){return null}
        function Optional(){return null}
        const routes = [{path:'/files/:file',Component:Detail},{path:'/files/:file?/*',Component:Optional}]
    """)
    command(tmp_path, "map", "sync")
    pattern = "/files/:file?/*"
    optional = save(tmp_path, pattern, "Optional")
    detail = save(tmp_path, "/files/abc", "Detail")
    fragment = save(tmp_path, "/files/abc#comments", "Comment lost")
    assert len({optional, detail, fragment}) == 3
    assert "/files/:id#comments" in command(tmp_path, "finding", "show", fragment)
    assert pattern in command(tmp_path, "finding", "show", optional)
    assert optional in command(tmp_path, "context", pattern)
    assert pattern in command(tmp_path, "trace", pattern)
