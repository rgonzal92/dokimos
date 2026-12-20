"""Reviewed application and Page scope of a General QA Requirement."""

import sqlite3

import msgspec

from dokimos.core.config import App
from dokimos.core.endpoints import declared_page_route
from dokimos.core.sanitize import shown

CHECKPOINTS = {
    "Render": "Ready Page shows usable content",
    "Interact": "Ordinary interaction leaves the Page responsive without a crash",
    "Persist": "After one authorized confirmed save, reopening shows the saved change",
    "Withhold": "User-facing screen shows no raw exception",
}


class Scope(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    application: str
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    prerequisites: tuple[str, ...]

    def __post_init__(self) -> None:
        App(self.application)
        pages = self.include + self.exclude
        if (
            shown(self.application) != self.application
            or not self.include
            or len(pages) > 50
            or len(set(pages)) != len(pages)
            or any(shown(p) != p or "#" in p or declared_page_route(p) != p for p in pages)
            or not 1 <= len(self.prerequisites) <= 20
        ):
            raise ValueError("Choose exact, distinct Page patterns and prerequisites")

    def supported(self, conn: sqlite3.Connection, repo: str) -> tuple[str, ...]:
        rows = conn.execute(
            """SELECT route_pattern FROM pages JOIN page_nodes USING(page_id) JOIN code_nodes USING(node_id)
               WHERE route_pattern IN (SELECT value FROM json_each(?)) GROUP BY route_pattern
               HAVING count(*)=1 AND repo_id=? AND attrs IS NOT NULL
               AND NOT coalesce(json_extract(attrs,'$.ambiguous'),0) ORDER BY route_pattern""",
            (msgspec.json.encode(self.include).decode(), repo),
        )
        return tuple(row[0] for row in rows)
