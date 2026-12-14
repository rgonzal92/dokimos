"""TEST-010. Source-to-navigation integration without real application code."""

from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from dokimos.codemap import sync
from dokimos.core.models import Locator
from dokimos.store import db, navigation
from sample_code import history, workspace


def test_multilanguage_sync(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    history(tmp_path / "web")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        counts = sync.sync_repos(conn, cfg.repos)
        assert counts == dict(parsed=8, files=8, pages=3, locators=3, unresolved=1)
        items = set(map(tuple, conn.execute("SELECT kind,name FROM code_nodes")))
        assert {
            ("route", "/orders"),
            ("route", "/invoices"),
            ("component", "StatusBadge"),
            ("store", "useOrderStore"),
            ("api", "/api/status"),
            ("handler", "StatusHandler"),
            ("flag", "preview"),
            ("query_param", "tab"),
            ("storage_key", "last"),
            ("guard", "(active)"),
            ("operation", "Watch"),
            ("operation", "Save"),
            ("resolver", "GetStatus"),
        } <= items
        edges = set(
            map(
                tuple,
                conn.execute("""SELECT a.name,b.name FROM code_edges e
            JOIN code_nodes a ON a.node_id=e.src JOIN code_nodes b ON b.node_id=e.dst"""),
            )
        )
        assert {
            ("/orders", "Orders"),
            ("Orders", "StatusBadge"),
            ("StatusBadge", "Status"),
            ("StatusBadge", "useOrderStore"),
            ("StatusBadge", "/api/status"),
            ("Status", "GetStatus"),
            ("GetStatus", "StatusHandler"),
            ("StatusHandler", "StatusValidator"),
        } <= edges
        rules = set(map(tuple, conn.execute("SELECT field,rule,value FROM schema_constraints")))
        assert {
            ("code", "required", "State"),
            ("note", "optional", "String"),
            ("State", "enum", "OPEN|CLOSED"),
            ("note", "min", "2"),
            ("note", "max", "20"),
            ("note", "regex", "/abc/"),
            ("note", "required", ""),
            ("Code", "max", "8"),
            ("access", "authorize", "required"),
            ("if", "guard_branch", "filter == null"),
        } <= rules
        page = navigation.ensure_page(conn, "/orders")
        assert navigation.get_locator(conn, page, "button_save") == Locator(
            page, "button_save", "#form", None, "button", "Save"
        )
        assert navigation.get_locator(conn, page, "add_line") == Locator(page, "add_line", test_id="add-line")
        assert navigation.get_locator(conn, page, "note") == Locator(page, "note", test_id="note")
        assert conn.execute("SELECT sample_path FROM route_samples").fetchone()[0] == "/orders"
        assert conn.execute("SELECT churn_30d FROM pages WHERE page_id=?", (page,)).fetchone()[0] == 1
        navigation.upsert_locator(conn, Locator(page, "note", test_id="newer"))
        with patch.object(sync, "parse_file", wraps=sync.parse_file) as spy:
            assert sync.sync_repos(conn, cfg.repos)["parsed"] == 0
            spy.assert_not_called()
            (tmp_path / "web/Badge.tsx").write_text("export function StatusBadge(){return null}")
            assert sync.sync_repos(conn, cfg.repos)["parsed"] == 1
            assert spy.call_count == 1 and spy.call_args.args[0] == "Badge.tsx"
        assert not conn.execute("SELECT * FROM schema_constraints WHERE rule='regex'").fetchall()
        assert navigation.get_locator(conn, page, "note") == Locator(page, "note", test_id="newer")
        assert not conn.execute("SELECT * FROM code_fts WHERE code_fts MATCH 'preview'").fetchall()
        assert sync.sync_repos(conn, cfg.repos, full=True)["parsed"] == 8
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_removal_exclusions_and_missing_repo(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    for directory in sync.SKIP - {".git"}:
        path = tmp_path / "web" / directory
        path.mkdir()
        (path / "skip.ts").write_text("bad")
    (tmp_path / "web/link.ts").symlink_to(tmp_path / "web/store.ts")
    with closing(db.connect(tmp_path / "index.db")) as conn:
        assert sync.sync_repos(conn, cfg.repos)["files"] == 8
        (tmp_path / "web/routes.tsx").rename(tmp_path / "web/old.txt")
        assert sync.sync_repos(conn, cfg.repos)["pages"] == 0
        assert sync.sync_repos(conn, cfg.repos[:1])["files"] == 5
        assert conn.execute("SELECT count(*) FROM locator_cache").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM route_samples").fetchone()[0] == 0
        (tmp_path / "api").rename(tmp_path / "moved")
        with pytest.raises(FileNotFoundError):
            sync.sync_repos(conn, cfg.repos)
        assert {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files")} == {
            "Badge.tsx",
            "Invoices.tsx",
            "Orders.tsx",
            "store.ts",
            "status.graphql",
        }
