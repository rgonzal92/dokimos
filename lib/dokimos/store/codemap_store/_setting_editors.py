"""Name the code that can write a setting, within one limit for the Pages shown."""

import sqlite3
import sys

import msgspec

from dokimos.core.sanitize import describe_effect, shown
from dokimos.store.codemap_store import _base, _graph
from dokimos.store.codemap_store._claims import setting_writers

_MAX_NODES = 8000
_MAX_LINKS = 32000
_UNVERIFIED = ("Additional setting writers unverified. Run trace.", "")
_LINKS = """SELECT src,count(*) FROM code_edges WHERE src IN (SELECT value FROM json_each(?))
    AND kind NOT IN ('guard','flag','storage_key','query_param','import','inner') GROUP BY src"""


class SettingEditors(msgspec.Struct, frozen=True):
    """Each writer of a setting, with the callers read to name its Pages.

    Keeping what each one costs gives any group of Pages the answer that they alone would get.
    `writes` holds each write as its setting, its description and where it is.
    """

    writers: dict[str, set[int]] = {}
    callers: dict[int, set[int]] = {}
    links: dict[int, int] = {}
    writes: dict[int, list[tuple[str, str, str]]] = {}

    def ordered(self, keys: set[str]) -> list[int]:
        return sorted({node for key in keys for node in self.writers.get(key, ())})

    def fits(self, seen: dict[int, int], node: int) -> bool:
        """Whether this writer is still inside the limit, after adding its callers to those `seen`."""
        seen.update((n, self.links.get(n, 0)) for n in self.callers.get(node, set()) - seen.keys())
        return node in self.callers and len(seen) <= _MAX_NODES and sum(seen.values()) <= _MAX_LINKS

    def of(self, keys: set[str]) -> list[tuple[str, str]]:
        """Code that can write these settings, as a description and where it is."""
        found: list[tuple[str, str]] = []
        seen: dict[int, int] = {}
        for node in self.ordered(keys):
            if not self.fits(seen, node) or node not in self.writes:
                return [*found, _UNVERIFIED]
            found.extend((text, site) for key, text, site in self.writes[node] if key in keys)
        return found


class EditorReader:
    """Read each writer once, however many groups of Pages ask for it.

    `SettingEditors.fits` applies the limits before anything here decodes a summary.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn, self.saved = conn, SettingEditors()
        self._graph = _graph.SourceGraph(
            conn, "", max_nodes=sys.maxsize, max_links=sys.maxsize - 1, check=lambda: None
        )

    def read(self, keys: set[str]) -> bool:
        """Read what can write these settings, or return False when the limit stops it."""
        saved, seen = self.saved, dict[int, int]()
        for key in keys - saved.writers.keys():
            saved.writers[key] = set() if "#" in key else setting_writers(self._graph, key)[0]
        for node in saved.ordered(keys):
            if node not in saved.callers:
                self._callers(node)
            if not saved.fits(seen, node):
                return False
            if node not in saved.writes:
                saved.writes[node] = self._writes(node)
        return True

    def _callers(self, node: int) -> None:
        found = self.saved.callers[node] = self._graph.raw("backward", {node}, _MAX_NODES + 1)
        if len(found) <= _MAX_NODES and (new := found - self.saved.links.keys()):
            self.saved.links.update(
                dict.fromkeys(new, 0) | dict(self._conn.execute(_LINKS, (_base.ids(new),)))
            )

    def _writes(self, node: int) -> list[tuple[str, str, str]]:
        graph, reach = self._graph, self.saved.callers[node]
        graph.neighbors(reach, False)
        routes = graph.roots(graph.bound({node}, reach, reverse=True))
        editor = ", ".join(sorted({shown(path) for path in routes.values()})) or "unmapped"
        owner = graph.nodes[node]
        return [
            (
                key,
                f"Possible editor {editor} {describe_effect(effect)[0]}",
                shown(f"{owner.repo}:{owner.path}:{effect.line}"),
            )
            for effect in owner.item.effects
            if effect.action == "writes" and (key := effect.setting_key)
        ]
