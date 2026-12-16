"""Shared binding and coverage facts for saved-map readers."""

import re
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
    "nonliteral import": "The import path is calculated at runtime.",
    "GraphQL parse failure": "The document could not be parsed.",
    "no local target": "No eligible local file matched. Check paths and Git-ignored untracked files.",
    "constructed default export unsupported": "Cannot link this instance to one local class.",
    "outside root": "The path would leave this source.",
    "multiple candidates": "More than one local target matched.",
    "no matching export": "The module has definitions but no matching export.",
    "no indexed definitions": "The module has no indexed definitions for this lookup.",
    "exported but unindexed": "The export has no matching indexed definition.",
    "export cycle": "Following exports led back to an earlier lookup.",
    "export limit": "Following exports reached the lookup limit.",
    "external re-export": "A local export points outside the resolved modules.",
    "unknown": "The link could not be classified or the saved reason is missing or unrecognized.",
    "unsupported project config": "The project settings could not be resolved safely.",
    "ambiguous project": "Multiple project configurations could apply.",
}

type WarningGroup = tuple[int, str, str, str]


def warning_groups(
    conn: sqlite3.Connection, repos: Iterable[str], source: int | None = None
) -> dict[WarningGroup, Counter[str]]:
    order = {repo: i for i, repo in enumerate(repos, 1)}
    if source is not None and source not in order.values():
        raise ValueError("Invalid source")
    groups: dict[WarningGroup, Counter[str]] = defaultdict(Counter)

    def add(repo: str, path: str, kind: str, reason: str) -> None:
        if repo not in order:
            raise ValueError("Unknown warning source")
        if source is not None and source != order[repo]:
            return
        normalized = re.sub(r"^[A-Za-z]:", "", path.replace("\\", "/"))
        if not normalized or "\0" in path or normalized.startswith("/") or ".." in normalized.split("/"):
            raise ValueError("Invalid warning path")
        stem, _, ext = path.rpartition("/")[2].rpartition(".")
        if not stem or ext not in ("ts", "tsx", "js", "jsx", "graphql", "gql", "cs"):
            ext = "other"
        groups[order[repo], ext, kind, reason if reason in REASONS else "unknown"][path] += 1

    sql = """SELECT repo_id,rel_path,
        CASE WHEN length(attrs)>65536 OR instr(attrs,char(0)) THEN '!' ELSE attrs END
        FROM code_nodes WHERE kind='unresolved'"""
    params: tuple[str, ...] = ()
    if source is not None:
        sql += " AND repo_id=?"
        params = (next(repo for repo, n in order.items() if n == source),)
    try:
        for repo, path, attrs in conn.execute(sql, params):
            item = msgspec.json.decode(attrs, type=Symbol) if attrs else None
            if item and item.kind != "unresolved":
                raise ValueError("Invalid warning")
            add(repo, path, "unresolved", item.reason if item else "unknown")
        for repo, path, reason in msgspec.json.decode(
            evidence.meta(conn, "source:aliases") or "[]", type=list[tuple[str, str, str]]
        ):
            add(repo, path, "alias", reason)
    except (msgspec.DecodeError, RecursionError) as exc:
        raise ValueError("Invalid saved warnings") from exc
    return groups


def breakdown(conn: sqlite3.Connection, repos: Iterable[str], source: int | None = None) -> list[str]:
    groups = sorted(warning_groups(conn, repos, source).items())
    visible = groups[:20] if source is None and len(groups) > 21 else groups
    rows = [
        f"Source {n} {ext} {kind}={files.total()} ({reason})" for (n, ext, kind, reason), files in visible
    ]
    if len(visible) < len(groups):
        hidden = groups[20:]
        sources = sorted({key[0] for key, _ in hidden})
        numbers = ", ".join(map(str, sources[:5]))
        if len(sources) > 5:
            numbers += f" and {len(sources) - 5} more"

        def totals(items: list[tuple[WarningGroup, Counter[str]]]) -> str:
            counts: Counter[str] = Counter()
            for key, files in items:
                counts[key[2]] += files.total()
            return f"unresolved={counts['unresolved']} alias={counts['alias']}"

        rows.append(
            f"{len(hidden)} groups omitted. Visible {totals(visible)}. Omitted {totals(hidden)}. "
            f"Sources {numbers}. Use map unresolved --source {sources[0]}."
        )
    return rows or ([] if source is None else [f"Source {source} has no unresolved references."])
