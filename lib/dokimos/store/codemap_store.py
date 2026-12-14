"""Persist extracted facts and resolve references, including imports of changed files."""

import posixpath
import re
import sqlite3
from collections import defaultdict

import msgspec

from dokimos.core.models import Locator, Symbol
from dokimos.store import navigation as nav
from dokimos.store.db import now_ms
from dokimos.store.findings import normalize_route

type Seeds = list[tuple[str, Locator]]


def index_file(
    conn: sqlite3.Connection,
    repo: str,
    path: str,
    digest: str,
    lang: str,
    symbols: list[Symbol],
    seeds: Seeds,
) -> None:
    conn.execute(
        "INSERT INTO indexed_files VALUES (?,?,?,?,?,?)",
        (repo, path, digest, lang, now_ms(), msgspec.json.encode(seeds).decode() if seeds else None),
    )
    unique: dict[tuple[str, str], Symbol] = {}
    for item in symbols:
        first = unique.setdefault((item.kind, item.name), item)
        if first is not item:
            first.refs.extend(item.refs)
            first.rules.extend(item.rules)
            first.aliases.extend(item.aliases)
    for item in unique.values():
        terms = re.sub(r"(?<=[a-z])(?=[A-Z])|[_/.-]", " ", " ".join([path, item.name, *item.aliases]))
        node_id = conn.execute(
            "INSERT INTO code_nodes(repo_id,rel_path,kind,name,terms,line,attrs) VALUES(?,?,?,?,?,?,?)",
            (repo, path, item.kind, item.name, terms, item.line, msgspec.json.encode(item).decode()),
        ).lastrowid
        conn.executemany(
            "INSERT OR IGNORE INTO schema_constraints(node_id,field,rule,value) VALUES(?,?,?,?)",
            ((node_id, *rule) for rule in item.rules),
        )
        if item.kind == "route":
            conn.execute("INSERT INTO page_nodes VALUES(?,?)", (nav.ensure_page(conn, item.name), node_id))


def seed_navigation(conn: sqlite3.Connection) -> None:
    # Retire only untouched seeds. Browser hits and healed locators belong to the user.
    prior = conn.execute("SELECT value FROM meta WHERE key='spec_seeds'").fetchone()
    if prior:
        for seed in msgspec.json.decode(prior[0], type=list[Locator]):
            if nav.get_locator(conn, seed.page_id, seed.intent) == seed:
                conn.execute(
                    "DELETE FROM locator_cache WHERE page_id=? AND intent=? AND hit_count=0",
                    (seed.page_id, seed.intent),
                )
    conn.execute("DELETE FROM route_samples WHERE source='playwright'")
    seeds = []
    for row in conn.execute("SELECT module_json FROM indexed_files WHERE module_json IS NOT NULL ORDER BY 1"):
        for path, locator in msgspec.json.decode(row[0], type=Seeds):
            route = normalize_route(path)
            page_id = nav.ensure_page(conn, route)
            if not locator.intent:
                conn.execute(
                    "INSERT OR IGNORE INTO route_samples VALUES(?,?,'playwright',?)",
                    (route, path, now_ms()),
                )
            elif not nav.get_locator(conn, page_id, locator.intent):
                saved = msgspec.structs.replace(locator, page_id=page_id)
                nav.upsert_locator(conn, saved)
                seeds.append(saved)
    conn.execute("INSERT OR REPLACE INTO meta VALUES('spec_seeds',?)", (msgspec.json.encode(seeds).decode(),))


def link(conn: sqlite3.Connection, churn: dict[tuple[str, str], int]) -> None:
    nodes = {}
    lookup: dict[tuple[str, str], set[int]] = defaultdict(set)
    files: dict[int, tuple[str, str]] = {}
    for row in conn.execute("SELECT node_id,repo_id,rel_path,attrs FROM code_nodes"):
        idx, repo, path, data = row
        item = msgspec.json.decode(data, type=Symbol)
        nodes[idx] = item
        files[idx] = repo, path
        for name in (item.name, *item.aliases):
            lookup[item.kind, name.lower()].add(idx)
            if item.kind in ("component", "store", "symbol", "operation"):
                lookup["import", name.lower()].add(idx)
                lookup[repo + ":" + posixpath.splitext(path)[0].removesuffix("/index"), name.lower()].add(idx)
    conn.execute("DELETE FROM code_edges")
    conn.execute("CREATE INDEX IF NOT EXISTS reverse_edges ON code_edges(dst,src)")
    outgoing: dict[int, set[int]] = defaultdict(set)
    for idx, item in nodes.items():
        repo, path = files[idx]
        for kind, target in set(item.refs):
            source, _, name = target.rpartition("#")
            targets = set[int]()
            if source.startswith("."):
                base = posixpath.normpath(posixpath.join(posixpath.dirname(path), source))
                targets = lookup.get((repo + ":" + re.sub(r"\.[jt]sx?$", "", base), name.lower()), set())
            if not targets:
                targets = lookup.get(("import" if kind == "render" else kind, name.lower()), set())
            for dst in targets - {idx}:
                outgoing[idx].add(dst)
                conn.execute("INSERT OR IGNORE INTO code_edges VALUES(?,?,?)", (idx, dst, kind))
    conn.execute("UPDATE pages SET churn_30d=0")
    for page, start in conn.execute("SELECT page_id,node_id FROM page_nodes"):
        seen = {start}
        frontier = seen.copy()
        for _ in range(6):
            frontier = {dst for n in frontier for dst in outgoing[n]} - seen
            seen.update(frontier)
        count = sum(churn.get(file, 0) for file in {files[n] for n in seen})
        conn.execute("UPDATE pages SET churn_30d=max(churn_30d,?) WHERE page_id=?", (count, page))
