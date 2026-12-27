"""Save one sync's files: update rows in place when no link can change, or rebuild and relink."""

import re
import sqlite3

import msgspec

from dokimos.core.endpoints import declared_page_route
from dokimos.core.models import Symbol
from dokimos.store import db
from dokimos.store import navigation as nav
from dokimos.store.codemap_store import _base, _sources
from dokimos.store.codemap_store._batch import FileExtract, GitHistory
from dokimos.store.codemap_store._cursor import SyncPlan
from dokimos.store.codemap_store._linking import link

_TERMS = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=\d)|[_/.-]")
_DELTA_SKIP_KINDS = frozenset(
    "operation fragment resolver registration api handler consumer worker validator input enum".split()
)
_CODE_NODE_TRIGGERS = (
    "DROP TRIGGER IF EXISTS code_nodes_insert",
    "DROP TRIGGER IF EXISTS code_nodes_delete",
    "DROP TRIGGER IF EXISTS code_nodes_update",
)
_FULL_CLEAR_SQL = (
    "DELETE FROM code_edges",
    "DELETE FROM schema_constraints",
    "DELETE FROM page_nodes",
    "DELETE FROM code_nodes",
    "DELETE FROM indexed_files",
)


def _merge(first: Symbol, item: Symbol) -> None:
    """Fold a repeated declaration into the first, marked ambiguous."""
    first.ambiguous = True
    first.reason = first.reason or item.reason
    first.effects.extend(item.effects)
    first.refs.extend(item.refs)
    offset = len(first.rules)
    first.control_rules.extend(
        msgspec.structs.replace(control, start=offset + control.start, end=offset + control.end)
        for control in item.control_rules
    )
    first.rules.extend(item.rules)
    first.aliases.extend(item.aliases)
    first.wrapped.update(item.wrapped)
    first.clients.extend(item.clients)
    first.spreads.extend(item.spreads)
    first.fragments.extend(item.fragments)
    first.links.extend(item.links)
    first.headings.extend(item.headings)
    first.issues.extend(issue for issue in dict.fromkeys(item.issues) if issue not in first.issues)


def _assign_guards(item: Symbol) -> None:
    """Keep one representative effect per property and owner, preferring a conditional render."""
    representative: dict[str, int] = {}
    for slot, effect in enumerate(item.effects):
        for key in effect.guards:
            if key not in representative or (
                effect.action == "renders" and item.effects[representative[key]].action != "renders"
            ):
                representative[key] = slot
        effect.guards = ()
    for key, slot in representative.items():
        item.effects[slot].guards += (key,)


def _prepare_symbols(symbols: list[Symbol]) -> None:
    """Merge repeated declarations in place. Run once: a second pass would repeat their effects."""
    unique: dict[tuple[str, str], Symbol] = {}
    for item in symbols:
        first = unique.setdefault((item.kind, item.name), item)
        if first is not item:
            _merge(first, item)
    for item in unique.values():
        if item.kind in ("operation", "fragment") and item.ambiguous:
            item.refs.clear()
            item.spreads.clear()
            item.issues.append("ambiguous document")
        item.refs = list(dict.fromkeys(item.refs))
        _assign_guards(item)
    symbols[:] = unique.values()


def _save_rules(conn: sqlite3.Connection, node_id: int | None, item: Symbol) -> None:
    if item.rules:
        conn.executemany(
            "INSERT OR IGNORE INTO schema_constraints(node_id,field,rule,value) VALUES(?,?,?,?)",
            ((node_id, *rule) for rule in item.rules),
        )


def _index_file(conn: sqlite3.Connection, entry: FileExtract, saved: int) -> None:
    repo, path = entry.repo, entry.path
    row = (repo, path, entry.digest, entry.lang, saved, entry.stored_json())
    conn.execute("INSERT INTO indexed_files VALUES (?,?,?,?,?,?)", row)
    pages = []
    for item in entry.symbols:
        terms = _TERMS.sub(" ", " ".join([path, item.name, *item.aliases]))
        node_id = conn.execute(
            "INSERT INTO code_nodes(repo_id,rel_path,kind,name,terms,line,attrs) VALUES(?,?,?,?,?,?,?)",
            (repo, path, item.kind, item.name, terms, item.line, msgspec.json.encode(item).decode()),
        ).lastrowid
        _save_rules(conn, node_id, item)
        if item.kind == "route":
            pages.append((nav.ensure_page(conn, declared_page_route(item.name)), node_id))
    if pages:
        conn.executemany("INSERT INTO page_nodes VALUES(?,?)", pages)


def _link_facts(item: Symbol) -> tuple[object, ...]:
    """Everything linking reads from a symbol. While it is unchanged, saved links stay right."""
    return (
        item.aliases,
        item.exported,
        item.owner,
        item.category,
        item.ambiguous,
        item.inputs,
        item.frame,
        item.route_matcher,
        item.frame_factory,
        item.refs,
        item.wrapped,
        item.issues,
        {(e.subject, e.value) for e in item.effects if e.action == "requests"},
        _sources.symbol_settings(item),
        _sources.symbol_guards(item),
    )


def _small_edit(plan: SyncPlan, prior: tuple[str, str]) -> bool:
    """Whether only a few known files changed, with the same sources, settings and evidence."""
    cursor = plan.cursor
    changed = {(c.repo, c.path) for c in plan.changes()}
    tests = {(s.repo, path) for s in plan.scans for path in s.test_files}
    return bool(
        not cursor.full
        and not cursor.upgrade
        and cursor.test_revision_ok
        and changed
        and not any(s.module_updates for s in plan.scans)
        and plan.states == cursor.previous_repos
        and len(changed) <= max(20, len(cursor.old_files) // 20)
        and cursor.configs_fp == plan.configs_fp
        and prior == (db.fingerprint(plan.knowledge), plan.prepared.published)
        and set(plan.deleted_files) == changed
        and not changed & tests
    )


def _clean_imports(conn: sqlite3.Connection, entry: FileExtract) -> bool:
    """Whether neither the saved nor the new module has aliases or failed imports to relink."""
    (saved,) = conn.execute(
        "SELECT module_json FROM indexed_files WHERE repo_id=? AND rel_path=?", (entry.repo, entry.path)
    ).fetchone()
    return not any(
        set(msgspec.json.decode(raw, type=dict[str, msgspec.Raw])) & {"aliases", "errors"}
        for raw in (saved, entry.module_json)
        if raw
    )


def _same_links(old: Symbol, new: Symbol, unresolved: bool) -> bool:
    return (
        new.kind not in _DELTA_SKIP_KINDS
        and not any(s.fragments or s.spreads or s.forwards for s in (old, new))
        and _link_facts(old) == _link_facts(new)
        and not (unresolved and old.line != new.line)
    )


def _matched_symbols(conn: sqlite3.Connection, entry: FileExtract) -> list[tuple[int, Symbol, Symbol]] | None:
    """Pair each saved symbol with its new version, or return None when a link could change."""
    old: dict[tuple[str, str], tuple[int, Symbol]] = {}
    unresolved = False
    for node_id, kind, name, attrs in conn.execute(
        "SELECT node_id,kind,name,attrs FROM code_nodes WHERE repo_id=? AND rel_path=?",
        (entry.repo, entry.path),
    ):
        if kind == "unresolved" and name.startswith("link:"):
            unresolved = True
        else:
            old[kind, name] = node_id, _base.SYM_DECODER.decode(attrs)
    new = {(item.kind, item.name): item for item in entry.symbols}
    if old.keys() != new.keys() or not all(_same_links(old[k][1], new[k], unresolved) for k in new):
        return None
    return [(*old[k], new[k]) for k in new]


def _update_in_place(conn: sqlite3.Connection, plan: SyncPlan, saved: int, prior: tuple[str, str]) -> bool:
    """Save a small edit without relinking. Return False, with nothing saved, if a link could change."""
    if not _small_edit(plan, prior):
        return False
    matched = []
    for entry in plan.changes():
        if not _clean_imports(conn, entry) or (symbols := _matched_symbols(conn, entry)) is None:
            return False
        matched.append((entry, symbols))
    for entry, symbols in matched:
        conn.execute(
            "UPDATE indexed_files SET blake3_hash=?,lang=?,last_synced_ms=?,module_json=? "
            "WHERE repo_id=? AND rel_path=?",
            (entry.digest, entry.lang, saved, entry.stored_json(), entry.repo, entry.path),
        )
        for node_id, old, new in symbols:
            conn.execute(
                "UPDATE code_nodes SET line=?,attrs=? WHERE node_id=?",
                (new.line, msgspec.json.encode(new).decode(), node_id),
            )
            if old.rules != new.rules:
                conn.execute("DELETE FROM schema_constraints WHERE node_id=?", (node_id,))
                _save_rules(conn, node_id, new)
    return True


def _clear(conn: sqlite3.Connection) -> list[str]:
    """Empty the graph and pause its search triggers, which would write a tombstone per deleted row."""
    triggers = [
        sql
        for (sql,) in conn.execute(
            "SELECT sql FROM sqlite_schema "
            "WHERE type='trigger' AND tbl_name='code_nodes' AND sql IS NOT NULL ORDER BY name"
        )
    ]
    for statement in (*_CODE_NODE_TRIGGERS, *_FULL_CLEAR_SQL):
        conn.execute(statement)
    return triggers


def _save_repos(conn: sqlite3.Connection, plan: SyncPlan, saved: int) -> None:
    conn.executemany(
        "INSERT INTO repos VALUES(?,?,?,?,?) ON CONFLICT(repo_id) DO UPDATE SET "
        "root=excluded.root,role=excluded.role,head_sha=excluded.head_sha,"
        "last_synced_ms=excluded.last_synced_ms",
        [v.row(k, saved) for k, v in plan.states.items()],
    )


def _saved_churn(conn: sqlite3.Connection) -> dict[tuple[str, str], int]:
    rows = _base.read_meta_json(conn, "source:churn", [], schema=list[tuple[str, str, int]])
    return {(repo, path): count for repo, path, count in rows}


def _rebuild(conn: sqlite3.Connection, plan: SyncPlan, saved: int, history: GitHistory | None) -> None:
    """Replace the changed files, or every file on a full sync, then relink the whole graph."""
    full = plan.cursor.full
    triggers = _clear(conn) if full else []
    stale = plan.cursor.previous_repos.keys() - plan.states.keys()
    conn.executemany("DELETE FROM repos WHERE repo_id=?", [(r,) for r in stale])
    if history:
        _save_repos(conn, plan, saved)
    if not full:
        conn.executemany("DELETE FROM indexed_files WHERE repo_id=? AND rel_path=?", plan.deleted_files)
    update = "UPDATE indexed_files SET module_json=? WHERE repo_id=? AND rel_path=?"
    for scan in plan.scans:
        for change in scan.changes:
            _index_file(conn, change, saved)
        # Free parsed symbol trees before full linking to bound peak RSS.
        scan.changes.clear()
        conn.executemany(update, ((raw, scan.repo, path) for path, raw in scan.module_updates.items()))
    conn.execute("DELETE FROM meta WHERE key='source:interfaces'")
    churn = history.churn if history else _saved_churn(conn)
    link(conn, churn, {e.fact.subject for e in plan.prepared.entries})
    if full:
        conn.execute("INSERT INTO code_fts(code_fts) VALUES('rebuild')")
    for sql in triggers:
        conn.execute(sql)


def save_files(
    conn: sqlite3.Connection, plan: SyncPlan, saved: int, history: GitHistory | None, prior: tuple[str, str]
) -> None:
    """Save the changed files and their links. `prior` is the saved declarations and evidence."""
    for change in plan.changes():
        _prepare_symbols(change.symbols)
    if history or not _update_in_place(conn, plan, saved, prior):
        _rebuild(conn, plan, saved, history)
