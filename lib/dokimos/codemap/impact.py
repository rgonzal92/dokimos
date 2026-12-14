"""Trace related declarations up to six edges in either direction."""

import math
import sqlite3
from typing import NamedTuple

import msgspec

from dokimos.store.findings import normalize_route


class Impact(NamedTuple):
    pages: list[sqlite3.Row]
    chain: list[str]
    rules: list[str]


def _ids(values: list[str] | set[int]) -> str:
    return msgspec.json.encode(list(values)).decode()


def _walk(conn: sqlite3.Connection, start: set[int], *, both: bool) -> dict[int, int]:
    distance = {idx: 0 for idx in start}
    frontier = start
    for depth in range(1, 7):
        if not frontier:
            break
        batch = _ids(frontier)
        next_ids = {
            r[0]
            for r in conn.execute(
                "SELECT dst FROM code_edges WHERE src IN (SELECT value FROM json_each(?))", (batch,)
            )
        }
        if both:
            next_ids.update(
                r[0]
                for r in conn.execute(
                    "SELECT src FROM code_edges WHERE dst IN (SELECT value FROM json_each(?))", (batch,)
                )
            )
        frontier = next_ids - distance.keys()
        distance.update(dict.fromkeys(frontier, depth))
    return distance


def compute_impact(conn: sqlite3.Connection, target: str | list[str], top: int = 10) -> Impact:
    if top < 1:
        raise ValueError("Expected a positive page limit")
    targets = [target] if isinstance(target, str) else target
    names = [normalize_route(t) if t.startswith("/") else t for t in targets]
    start = {
        r[0]
        for r in conn.execute(
            """WITH targets AS (SELECT value FROM json_each(?))
        SELECT node_id FROM code_nodes WHERE name COLLATE NOCASE IN targets
          OR repo_id||':'||rel_path IN targets OR rel_path IN targets""",
            (_ids(names),),
        )
    }
    distance = _walk(conn, start, both=True)
    pages = conn.execute(
        """SELECT p.*,pn.node_id FROM pages p LEFT JOIN page_nodes pn USING(page_id)
        WHERE pn.node_id IN (SELECT value FROM json_each(?))
           OR route_pattern IN (SELECT value FROM json_each(?))
        ORDER BY route_pattern""",
        (_ids(set(distance)), _ids(names)),
    ).fetchall()
    pages.sort(
        key=lambda p: 0.75 ** distance.get(p["node_id"], 0) * (1 + math.log1p(p["churn_30d"]) / 10),
        reverse=True,
    )
    chosen = list({p["page_id"]: p for p in pages}.values())[:top]
    related = _walk(conn, {p["node_id"] for p in chosen if p["node_id"]}, both=False)
    omitted = {p["node_id"] for p in pages if p not in chosen}
    included = _ids((set(distance) | set(related)) - omitted)
    chain, rules = [], []
    for row in conn.execute(
        """SELECT n.*,group_concat(DISTINCT d.name) AS targets FROM code_nodes n
            LEFT JOIN code_edges e ON e.src=n.node_id LEFT JOIN code_nodes d ON d.node_id=e.dst
            WHERE n.node_id IN (SELECT value FROM json_each(?)) GROUP BY n.node_id ORDER BY n.node_id""",
        (included,),
    ):
        anchor = f"{row['repo_id']}:{row['rel_path']}:{row['line']}"
        label = f"{row['kind']} {row['name']} ({anchor})"
        if row["kind"] in {"flag", "query_param", "storage_key", "guard"}:
            rules.append(label)
        else:
            chain.append(label + (" -> " + row["targets"] if row["targets"] else ""))
    for repo, path, line, field, rule, value in conn.execute(
        """SELECT repo_id,rel_path,line,field,rule,value
        FROM schema_constraints JOIN code_nodes USING(node_id)
        WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY repo_id,rel_path,line,field,rule""",
        (included,),
    ):
        rules.append(f"{field} {rule} {value} ({repo}:{path}:{line})")
    return Impact(chosen, chain, rules)
