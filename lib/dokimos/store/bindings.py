"""Shared binding and coverage facts for saved-map readers."""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Set

import msgspec

from dokimos.core.models import Symbol
from dokimos.store import evidence

TENTATIVE = "[tentative: name-only binding]"
WRAPPED = "[tentative: wrapped component, permission unverified]"
UNVERIFIED = "resolver binding unverified"


class Links(msgspec.Struct, omit_defaults=True):
    issues: list[str] = []
    failed_aliases: dict[str, set[str]] = {}
    tentative: set[int] = set()
    wrapped: dict[int, int] = {}
    # One group per root field, including rejected candidates for availability checks.
    resolvers: dict[str, dict[int, str]] = {}


def selected(groups: Links, unavailable: Set[int]) -> tuple[set[int], set[int], set[int]]:
    accepted: set[int] = set()
    leads: set[int] = set()
    rejected: set[int] = set()
    for group in groups.resolvers.values():
        marked = {k for k, v in group.items() if v == "marked"}
        possible = marked or {k for k, v in group.items() if v == "fallback"}
        if len(possible) != 1 or not unavailable.isdisjoint(group):
            possible = set()
        accepted.update(possible)
        if not marked:
            leads.update(possible)
        rejected.update(group.keys() - possible)
    return accepted, leads, rejected - accepted


def save_resolvers(
    nodes: dict[int, Symbol], files: dict[int, tuple[str, str]], links: dict[int, Links]
) -> None:
    registrations = {(files[i][0], s.name) for i, s in nodes.items() if s.kind == "registration"}
    owners: dict[tuple[str, str], set[str]] = defaultdict(set)
    for i, s in nodes.items():
        if s.kind == "resolver":
            owners[files[i][0], s.owner].add(files[i][1])
    for i, facts in links.items():
        for group in facts.resolvers.values():
            for dest in group:
                target = nodes[dest]
                key = files[dest][0], target.owner
                if target.ambiguous or (target.category and target.category != nodes[i].category):
                    group[dest] = "conflict"
                elif target.category or (key in registrations and len(owners[key]) == 1):
                    group[dest] = "marked"
                else:
                    group[dest] = "fallback"


def load(conn: sqlite3.Connection, keys: set[int] | None = None) -> dict[int, Links]:
    sql = "SELECT key,value FROM meta WHERE key GLOB 'source:links:*'"
    if keys is not None:
        sql = "SELECT key,value FROM meta WHERE key IN (SELECT 'source:links:'||value FROM json_each(?))"
        return {
            int(k.split(":")[-1]): msgspec.json.decode(v, type=Links)
            for k, v in conn.execute(sql, (msgspec.json.encode(list(keys)).decode(),))
        }
    return {int(k.split(":")[-1]): msgspec.json.decode(v, type=Links) for k, v in conn.execute(sql)}


REASONS = {
    "nonliteral import",
    "GraphQL parse failure",
    "no local target",
    "outside root",
    "multiple candidates",
    "no matching export",
    "no indexed definitions",
    "exported but unindexed",
    "export cycle",
    "export limit",
    "external re-export",
    "unknown",
    "unsupported project config",
    "ambiguous project",
}


def breakdown(conn: sqlite3.Connection, repos: Iterable[str], source: int | None = None) -> list[str]:
    order = {repo: i for i, repo in enumerate(repos, 1)}
    if source is not None and source not in order.values():
        raise ValueError("Invalid source")
    counts: Counter[tuple[int, str, str, str]] = Counter()

    def add(repo: str, path: str, kind: str, reason: str) -> None:
        ext = path.rpartition(".")[2]
        if ext not in ("ts", "tsx", "js", "jsx", "graphql", "gql", "cs"):
            ext = "other"
        if source is None or source == order[repo]:
            counts[order[repo], ext, kind, reason if reason in REASONS else "unknown"] += 1

    for repo, path, attrs in conn.execute(
        "SELECT repo_id,rel_path,attrs FROM code_nodes WHERE kind='unresolved'"
    ):
        add(repo, path, "unresolved", msgspec.json.decode(attrs, type=Symbol).reason if attrs else "unknown")
    for repo, path, reason in msgspec.json.decode(
        evidence.meta(conn, "source:aliases") or "[]", type=list[tuple[str, str, str]]
    ):
        add(repo, path, "alias", reason)
    rows = [
        f"Source {n} {ext} {kind}={count} ({reason})"
        for (n, ext, kind, reason), count in sorted(counts.items())
    ]
    if source is None and len(rows) > 20:
        omitted = sum(value for _, value in sorted(counts.items())[20:])
        return rows[:20] + [
            f"{len(rows) - 20} rows omitted ({omitted} warnings). Use map unresolved --source N."
        ]
    return rows or ([] if source is None else [f"Source {source} has no unresolved references."])
