"""Saved link certainty for Impact: which links are wrapped, tentative, rejected or unverified."""

import sqlite3
from collections import defaultdict

import msgspec

from dokimos.store import db
from dokimos.store.codemap_store import _base
from dokimos.store.codemap_store._impact_match import Matches

_ALIASES = (
    "SELECT key,value FROM meta WHERE key GLOB 'source:links:*' "
    "AND json_type(value,'$.failed_aliases') IS NOT NULL"
)


class LinkFacts:
    """Link facts for the definitions a lookup reached, read once each."""

    def __init__(self, conn: sqlite3.Connection, found: Matches) -> None:
        self.conn, self.found = conn, found
        self.saved = bool(conn.execute("SELECT 1 FROM meta WHERE key GLOB 'source:links:*'").fetchone())
        self.facts: dict[int, _base.Links] = {}
        self.selected: dict[int, set[int]] = {}
        self.rejected: set[int] = set()
        self.warnings: dict[int, set[str]] = defaultdict(set)
        self.uncertain = False
        # Rejected resolvers and failed aliases can warn even outside the matched paths.
        self.aliases: dict[int, _base.Links] = {}
        if self.saved and db.meta(conn, "source:aliases") not in ("", "[]"):
            self.aliases = {
                int(k.split(":")[-1]): msgspec.json.decode(v, type=_base.Links)
                for k, v in conn.execute(_ALIASES)
            }

    def note_aliases(self, facts: dict[int, _base.Links]) -> None:
        for fact in facts.values():
            self.found.notes.update(
                note for note, keys in fact.failed_aliases.items() if not self.found.lower.isdisjoint(keys)
            )

    def _apply(self, facts: dict[int, _base.Links], hydrate: bool) -> None:
        self.facts.update(facts)
        if hydrate and (targets := {n for f in facts.values() for g in f.resolvers.values() for n in g}):
            self.found.hydrate(targets)
        self.note_aliases(facts)
        for key, fact in facts.items():
            if fact.resolvers:
                self.selected[key], leads, removed, unverified = _base.selected(fact, self.found.unavailable)
                fact.tentative.update(leads)
                self.rejected.update(removed & self.found.start)
                if unverified:
                    self.warnings[key].add(_base.UNVERIFIED)
            self.warnings[key].update(fact.issues)

    def load(self, sources: set[int], *, hydrate: bool) -> None:
        """Read the facts still missing. `hydrate` also reads the label of every resolver they name."""
        if not self.facts and self.aliases:
            self._apply(self.aliases, hydrate)
        if self.saved and (todo := sources - self.facts.keys()):
            self._apply(_base.load_links(self.conn, todo), hydrate)
        self.uncertain = bool(
            self.found.competing or any(f.wrapped or f.tentative for f in self.facts.values())
        )

    def tentative(self, src: int, dst: int) -> bool:
        return src in self.facts and dst in self.facts[src].tentative

    def markers(self, *paths: tuple[int, ...]) -> str:
        """The labels that warn about uncertain links along these paths."""
        if not self.uncertain:
            return ""
        tags = set()
        for path in paths:
            for src, dst in zip(path, path[1:], strict=False):
                if not (fact := self.facts.get(src)):
                    continue
                if dst in fact.wrapped:
                    label = _base.wrapper(fact.wrapped[dst][1])
                    tags.add(f"[tentative: {label}]" if "permission" in label else f"[{label}]")
                if dst in fact.tentative:
                    tags.add(_base.TENTATIVE)
        prefix = "".join(label + " " for label in sorted(tags))
        if any(not self.found.competing.isdisjoint(path) for path in paths):
            prefix += "[tentative: multiple matching definitions] "
        return prefix
