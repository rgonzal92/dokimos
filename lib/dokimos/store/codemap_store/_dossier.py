"""Read everything one lookup needs from the Source Map, once, under the caller's snapshot."""

import sqlite3
from itertools import chain

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.obligations import InventoryLimits, ObligationInventory, TicketTerms
from dokimos.store import db
from dokimos.store.codemap_store import _base, _batch, _queries
from dokimos.store.codemap_store._details import DetailReader, PageDetails
from dokimos.store.codemap_store._evidence import GENERATION, Entry, read_entries
from dokimos.store.codemap_store._impact import ImpactSearch, SearchState
from dokimos.store.codemap_store._impact_code import ImpactCode, read_code
from dokimos.store.codemap_store._impact_scope import Scope
from dokimos.store.codemap_store._inventory import inventory_pages, project
from dokimos.store.codemap_store._pages import Impact, Window
from dokimos.store.codemap_store._ranking import PacketRanking, PageFinder, PageLead
from dokimos.store.codemap_store._setting_editors import EditorReader, SettingEditors
from dokimos.store.codemap_store._sources import excluded_alias_followup, source_notice


class IncompatibleMap(ValueError):
    """The saved map cannot be read with this Workspace."""


class DossierQuery(msgspec.Struct, frozen=True):
    """What to look up, how many Pages to rank and which views to read for.

    `target` is the lookup as typed. A route with a #fragment there selects the Findings filed on it.
    `packet` reads what a Context Packet shows, and `inventory` projects an Obligation Inventory.
    """

    targets: list[str]
    terms: TicketTerms = TicketTerms()
    target: str = ""
    pages: int = 10
    packet: bool = True
    inventory: InventoryLimits | None = None


class Dossier(msgspec.Struct, frozen=True):
    """One read of the Source Map. Nothing here goes back to the database."""

    targets: list[str] = []
    ranking: PacketRanking = PacketRanking()
    details: dict[int, PageDetails] = {}
    notes: tuple[str, ...] = ()
    alias_note: str = ""
    notice: str = ""
    saved_ms: int | None = None
    inventory: ObligationInventory = ObligationInventory()
    code: ImpactCode | None = None
    declared: list[tuple[Entry, str]] = []
    editors: SettingEditors = SettingEditors()

    def behind(self, shown: tuple[PageLead, ...]) -> tuple[Impact, tuple[str, ...]]:
        """The Impact and prerequisites of the Pages shown, without what only the others reach."""
        ranked, routes = self.ranking.pages, {lead.page.route_pattern for lead in shown}
        every = chain((lead.page.route_pattern for lead in ranked.leads), ranked.more)
        more = tuple(route for route in every if route not in routes)
        if self.code is None:
            return Impact(tuple(lead.page for lead in shown), more), ()
        scope = _scope(self.code, shown, whole=not more)
        impact = scope.impact(more)
        impact = msgspec.structs.replace(impact, notes=(*filter(None, (self.alias_note,)), *impact.notes))
        return impact, scope.prerequisites(self.declared, self.editors)


def _scope(code: ImpactCode, leads: tuple[PageLead, ...], *, whole: bool) -> Scope:
    return Scope(code, [(lead.page, lead.node) for lead in leads], whole=whole)


def compute_impact(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    target: str | list[str],
    top: int = 10,
    *,
    after: str | None = None,
) -> Impact:
    if top < 1:
        raise ValueError("Expected a positive page limit")
    generation, _ = _queries.check_workspace(conn, cfg)
    database = conn.execute("PRAGMA database_list").fetchone()[2]
    scope = db.fingerprint(database, cfg.app.base_url, cfg.repos, target, top)
    window = Window(top, scope, generation[:24], after)
    targets = [target] if isinstance(target, str) else target
    search = SearchState(conn, targets, window, by_order=False).result()
    pages = list(zip(search.pages, search.page_nodes, strict=True))
    impact = Scope(read_code(conn, search), pages).impact(search.more)
    gaps = tuple(filter(None, (source_notice(conn, cfg), *impact.gaps)))
    cursors = tuple(window.after(shown) for shown in range(1, len(impact.pages) + 1))
    return msgspec.structs.replace(impact, gaps=gaps, restarted=window.restarted, cursors=cursors)


def read_evidence(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, synced: _batch.SyncResult | None = None
) -> tuple[list[tuple[Entry, str]], str]:
    """Validate the map under the caller's snapshot, then return its declarations and any notice."""
    publication = synced.publication if synced else None
    published = None
    try:
        if publication and publication.generation == db.meta(conn, GENERATION):
            roots, published = publication.roots, publication.active
        else:
            _, roots = _queries.check_workspace(conn, cfg)
    except _base.MapRefreshRequired:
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
    return entries, "\n".join(filter(None, (source_notice(conn, cfg), notice)))


def read_dossier(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    query: DossierQuery,
    synced: _batch.SyncResult | None = None,
) -> Dossier:
    """Rank the Pages once and read the code, tests, locators and Findings behind them.

    The two views rank a ticket differently, and share every search and Page they have in common.
    """
    declared, evidence = read_evidence(conn, cfg, synced)
    finder = PageFinder(conn, query.targets, query.terms, query.pages)
    editors, notices = EditorReader(conn), (evidence, finder.notice)
    ranking, notes, code, covered = PacketRanking(), tuple[str, ...](), None, None
    if query.inventory:
        ranked, gaps = finder.inventory()
        covered = inventory_pages(ranked, (*notices, *gaps), only_direct=query.terms != TicketTerms())
    if query.packet:
        ranking, search, notes = finder.packet()
        shared = bool(covered and covered.whole and covered.search is search)
        whole = shared or not ranking.pages.more
        code = _read_code(conn, cfg, search, ranking.candidates(), whole=whole)
        _read_editors(editors, code, ranking, declared)
    details = DetailReader(conn, cfg.app.base_url, query.target).read(
        [lead.page for lead in ranking.candidates()],
        [lead.page for lead in covered.leads] if covered else [],
        query.inventory,
    )
    inventory = ObligationInventory()
    if covered and query.inventory:
        listed = code
        if not listed or listed.search is not covered.search:
            listed = _read_code(conn, cfg, covered.search, covered.leads, whole=covered.whole)
        inventory = project(covered, listed, declared, editors, details, query.inventory)
        inventory = msgspec.structs.replace(inventory, generation=db.meta(conn, GENERATION))
    unmapped = code is not None and None in code.search.page_nodes
    return Dossier(
        targets=finder.targets,
        ranking=ranking,
        details=details,
        notes=notes,
        alias_note=excluded_alias_followup(conn, cfg) if unmapped else "",
        notice="\n".join(filter(None, notices)),
        saved_ms=_queries.saved_ms(conn),
        inventory=inventory,
        code=code,
        declared=declared,
        editors=editors.saved,
    )


def _read_code(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    search: ImpactSearch,
    leads: tuple[PageLead, ...],
    *,
    whole: bool,
) -> ImpactCode:
    """Leave out code that none of the `leads` reaches, once some Pages are sure to be left out."""
    pages = None if whole else [lead.node for lead in leads if lead.node]
    return read_code(conn, search, cfg.map.permission_helpers, pages=pages, details=True)


def _read_editors(
    reader: EditorReader, code: ImpactCode, ranking: PacketRanking, declared: list[tuple[Entry, str]]
) -> None:
    """Read what can write the settings behind these Pages.

    When that passes the limit, read for each number of leading Pages, so that hidden Pages never use it up.
    """
    leads, every = ranking.pages.leads, ranking.candidates()
    if reader.read(_scope(code, every, whole=not ranking.pages.more).claims(declared)[1]):
        return
    named = tuple(lead for lead in every if lead.page.route_pattern in ranking.named)
    for count in range(1, len(leads) + 1):
        for front in {(), named}:
            reader.read(_scope(code, (*front, *leads[:count]), whole=False).claims(declared)[1])
