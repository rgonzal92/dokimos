"""Read Impact and Context Packet evidence from a validated Workspace."""

import sqlite3
from collections.abc import Sequence

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.codemap_store import _impact
from dokimos.store.codemap_store._evidence import GENERATION, Entry, read_entries
from dokimos.store.codemap_store._pages import Impact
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


def compute_impact(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    target: str | list[str],
    top: int = 10,
    declared: Sequence[tuple[Entry, str]] | None = (),
    *,
    ranked: bool = False,
) -> Impact:
    """Rank Pages by target order when ranked. Pass declared=None to omit packet-only details."""
    if top < 1:
        raise ValueError("Expected a positive page limit")
    store.check_workspace(conn, cfg)
    impact = _impact.compute_impact(conn, target, top, declared, ranked=ranked)
    if notice := source_notice(conn, cfg):
        return msgspec.structs.replace(impact, chain=(notice, *impact.chain))
    return impact


def read_packet(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    targets: list[str],
    *,
    query: str = "",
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
    notice = "\n".join(filter(None, (source_notice(conn, cfg), notice)))
    impact = _impact.compute_impact(conn, targets, declared=entries, packet=True) if targets else Impact()
    keyword = more_matches = False
    if query and not (impact.pages or impact.more):
        matches, more_matches = _keyword_matches(conn, query)
        if matches:
            targets, keyword = matches, True
            impact = _impact.compute_impact(conn, targets, declared=entries, ranked=True, packet=True)
    return PacketMap(targets, entries, impact, notice, saved_ms(conn), more_matches, keyword)


def saved_ms(conn: sqlite3.Connection) -> int | None:
    stamp: int | None = conn.execute(
        """SELECT max(last_synced_ms) FROM (
               SELECT last_synced_ms FROM indexed_files UNION ALL SELECT last_synced_ms FROM repos
           ) WHERE last_synced_ms BETWEEN 0 AND ?""",
        (store._MAX_SAVED_MS,),
    ).fetchone()[0]
    return stamp
