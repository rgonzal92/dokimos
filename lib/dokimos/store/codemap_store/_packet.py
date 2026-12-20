"""Read Impact and Context Packet evidence from a validated Workspace."""

import sqlite3
from collections.abc import Sequence

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.sanitize import shown
from dokimos.store import codemap_store as store
from dokimos.store import db, navigation
from dokimos.store.codemap_store import _impact
from dokimos.store.codemap_store._evidence import GENERATION, Entry, read_entries
from dokimos.store.codemap_store._pages import Impact, Window
from dokimos.store.codemap_store._sources import source_notice


class IncompatibleMap(ValueError):
    """The saved map cannot be read with this Workspace."""


class PacketMap(msgspec.Struct, frozen=True):
    targets: list[str]
    entries: list[tuple[Entry, str]]
    impact: Impact
    notice: str
    saved_ms: int | None
    more_matches: bool = False
    keyword: bool = False


def _keyword_matches(conn: sqlite3.Connection, query: str, limit: int = 12) -> tuple[list[str], bool]:
    """Files with the best-ranked matching name or UI Text first."""
    sql = """SELECT repo_id||':'||rel_path FROM code_fts JOIN code_nodes ON node_id=code_fts.rowid
             WHERE code_fts MATCH ? AND kind!='unresolved'
             GROUP BY repo_id,rel_path ORDER BY min(rank) LIMIT ?"""
    files = [r[0] for r in conn.execute(sql, (query, limit + 1))]
    return files[:limit], len(files) > limit


def _named_pages(conn: sqlite3.Connection, names: tuple[str, ...]) -> tuple[dict[str, str], str]:
    """Match an entire route, rendered component or distinctive UI phrase, never its router file."""
    paths = {name: navigation.mapped_route(conn, name) for name in names if name.startswith("/")}
    keys = {name.casefold() for name in names if name not in paths}
    keys.update(path.casefold() for path in paths.values() if path)
    sql = """WITH terms AS (SELECT value FROM json_each(?))
        SELECT DISTINCT p.route_pattern, t.line, t.repo_id, t.rel_path
        FROM pages p JOIN page_nodes pn USING(page_id)
        LEFT JOIN code_edges e ON pn.node_id=e.src AND e.kind='render'
        LEFT JOIN code_nodes c ON c.node_id=e.dst
        LEFT JOIN code_nodes t ON t.repo_id=c.repo_id AND t.rel_path=c.rel_path AND t.kind='ui_text'
            AND instr(t.name,' ')>0 AND lower(t.name) IN terms
        WHERE lower(p.route_pattern) IN terms OR lower(substr(p.route_pattern,2)) IN terms
            OR lower(c.name) IN terms OR t.node_id IS NOT NULL
        ORDER BY p.route_pattern, t.line"""
    result: dict[str, str] = {}
    for route, line, repo, path in conn.execute(sql, (msgspec.json.encode(sorted(keys)),)):
        label = f"phrase lead ({shown(f'{repo}:{path}:{line}')})" if line else "ticket name"
        result.setdefault(route, label)
    missing = sum(path not in result for path in paths.values())
    gap = f"Gap: {missing} ticket route{'s' if missing > 1 else ''} unresolved. Run trace."
    return result, gap if missing else ""


def _reconcile(
    conn: sqlite3.Connection,
    targets: list[str],
    entries: list[tuple[Entry, str]],
    prior: Impact,
    named: dict[str, str],
    keyword: bool,
) -> Impact:
    evidence = {}
    if not keyword:
        for page in prior.pages:
            reason = f" {page.reason}" if page.route_pattern in named else ""
            evidence[page.route_pattern] = f"Git lead{reason} · "
    for route, label in named.items():
        evidence[route] = f"{label} · " + evidence.get(route, "")
    seeds = list(named)
    if not keyword or prior.pages or prior.more:
        seeds.extend(targets)
    return _impact.compute_impact(conn, seeds, Window(10), entries, ranked=keyword, packet=evidence)


def compute_impact(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    target: str | list[str],
    top: int = 10,
    declared: Sequence[tuple[Entry, str]] | None = (),
    *,
    after: str | None = None,
) -> Impact:
    """Pass declared=None to omit packet-only details."""
    if top < 1:
        raise ValueError("Expected a positive page limit")
    generation, _ = store.check_workspace(conn, cfg)
    database = conn.execute("PRAGMA database_list").fetchone()[2]
    scope = db.fingerprint(database, cfg.app.base_url, cfg.repos, target, top)
    window = Window(top, scope, generation[:24], after)
    impact = _impact.compute_impact(conn, target, window, declared)
    if notice := source_notice(conn, cfg):
        impact = msgspec.structs.replace(impact, chain=(notice, *impact.chain))
    return window.preview(impact) if declared is None else impact


def read_packet(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    targets: list[str],
    *,
    query: str = "",
    names: tuple[str, ...] = (),
    synced: store.SyncResult | None = None,
) -> PacketMap:
    """Read together under the caller's snapshot, including any ranked keyword lookup."""
    publication = synced.publication if synced else None
    published = None
    try:
        if publication and publication.generation == db.meta(conn, GENERATION):
            roots, published = publication.roots, publication.active
        else:
            _, roots = store.check_workspace(conn, cfg)
    except store.MapRefreshRequired:
        raise
    except (ValueError, OSError, sqlite3.Error) as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise
        raise IncompatibleMap("No compatible saved map") from exc
    try:
        entries, gaps = read_entries(conn, cfg, roots, published=published)
        notice = "Gap: Workspace evidence incomplete. Run trace." if gaps else ""
    except (ValueError, OSError):
        entries, notice = [], "Gap: Workspace evidence unavailable. Declarations unreadable. Run trace."
    named, missing = _named_pages(conn, names) if names else ({}, "")
    notice = "\n".join(filter(None, (source_notice(conn, cfg), notice, missing)))
    impact = _impact.compute_impact(conn, targets, Window(10), entries, packet={}) if targets else Impact()
    keyword = more_matches = False
    if query and not (impact.pages or impact.more):
        matches, more_matches = _keyword_matches(conn, query)
        if matches:
            targets, keyword = matches, True
            if not named or store.words(query) - {"or"} - store.words(" ".join(named)):
                impact = _impact.compute_impact(conn, targets, Window(10), entries, ranked=True, packet={})
                named = {k: v for k, v in named.items() if k not in {p.route_pattern for p in impact.pages}}

    if named:
        impact = _reconcile(conn, targets, entries, impact, named, keyword)
    return PacketMap(targets, entries, impact, notice, saved_ms(conn), more_matches, keyword)


def saved_ms(conn: sqlite3.Connection) -> int | None:
    stamp: int | None = conn.execute(
        """SELECT max(last_synced_ms) FROM (
               SELECT last_synced_ms FROM indexed_files UNION ALL SELECT last_synced_ms FROM repos
           ) WHERE last_synced_ms BETWEEN 0 AND ?""",
        (store._MAX_SAVED_MS,),
    ).fetchone()[0]
    return stamp
