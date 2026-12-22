"""Find Pages and definitions by the words of a phrase."""

import heapq
import re
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

import msgspec

from dokimos.codemap.trace import _format as fmt
from dokimos.codemap.trace._routes import compatible_route
from dokimos.codemap.trace._run import Run
from dokimos.core.endpoints import declared_page_route
from dokimos.core.sanitize import shown as safe
from dokimos.store import codemap_store as store
from dokimos.store import db

_FILLER = frozenset("a an the for to in on of when and with click open view select".split())
_ACTIONS = {"save", "submit", "export", "delete", "cancel"}
_SPELLINGS: dict[str, set[str]] = defaultdict(set)
for _variant, _stem in store.VARIANTS.items():
    _SPELLINGS[_stem].add(_variant)
_STR_LIST_DECODER = msgspec.json.Decoder(list[str])


def _rows(run: Run, sql: str, params: tuple[object, ...]) -> Iterator[Any]:
    cur = db.tuple_cursor(run.conn)
    for idx, row in enumerate(cur.execute(sql, params)):
        if idx & 127 == 0:
            run.check()
        yield row


def _components(run: Run, query: str, terms: set[str]) -> Iterator[tuple[str, str, str, int]]:
    sql = """SELECT n.node_id, n.repo_id, n.rel_path, n.name
             FROM code_fts JOIN code_nodes n ON code_fts.rowid=n.node_id
             WHERE code_fts MATCH ? AND n.kind='component'"""
    for nid, repo, rel, name in _rows(run, sql, (query,)):
        if len(store.words(name) & terms) >= 2:
            yield repo, rel, name, nid


def _definitions(
    run: Run, query: str, terms: set[str]
) -> Iterator[tuple[bool, int, str, str, str, str, int]]:
    sql = """SELECT n.node_id, n.repo_id, n.rel_path, n.kind, n.name,
                    CASE WHEN instr(n.attrs,'"aliases"')>0 AND length(n.attrs) BETWEEN 1 AND ?
                         THEN json_extract(n.attrs,'$.aliases') END
             FROM code_fts JOIN code_nodes n ON code_fts.rowid=n.node_id
             WHERE code_fts MATCH ?
               AND n.kind NOT IN (SELECT value FROM json_each(?))"""
    for nid, repo, rel, kind, name, raw in _rows(run, sql, (store.MAX_SUMMARY, query, store.UNLINKED_JSON)):
        cov = len(store.words(name) & terms)
        match = cov or (raw and any(store.words(a) & terms for a in _STR_LIST_DECODER.decode(raw)))
        yield not match, -cov, repo, rel, kind, name, nid


def _hits(run: Run, terms: set[str], *, primary: bool) -> set[int]:
    """Search component names for two of the words, or every definition for any of them."""
    query = " OR ".join(f'"{term}"' for term in sorted(terms))
    if primary:
        found = [row[-1] for row in heapq.nsmallest(101, _components(run, query, terms))]
    else:
        top = heapq.nsmallest(101, _definitions(run, query, terms))
        # File paths are indexed too. Use those hits only when no name or alias matched.
        found = [row[-1] for row in top if row[0] == top[0][0]]
    if len(found) > 100:
        run.add_gap("partial: additional search hits omitted", tier=0)
    return set(found[:100])


def _control_leads(run: Run, terms: set[str]) -> list[str]:
    needles = [{t, *_SPELLINGS.get(t, ())} for t in terms]
    sql = """SELECT route_pattern,intent,test_id,aria_name FROM pages p
        CROSS JOIN locator_cache l ON l.page_id=p.page_id ORDER BY route_pattern,intent LIMIT 5001"""
    rows = db.tuple_cursor(run.conn).execute(sql)
    pages: list[str] | None = None
    result: list[str] = []
    for i, (path, intent, test_id, label) in enumerate(rows):
        if i == 5000:
            run.add_gap("partial control scan")
            break
        raw = f"{intent} {test_id or ''} {label or ''}"
        hay = raw.casefold()
        if all(any(n in hay for n in group) for group in needles) and terms <= store.words(raw):
            result.append(safe(declared_page_route(path)) + " Intent Locator, effects unknown")
            if ":" in path:
                if pages is None:
                    page_sql = "SELECT route_pattern FROM pages ORDER BY route_pattern LIMIT 2000"
                    pages = [p for (p,) in db.tuple_cursor(run.conn).execute(page_sql)]
                result.extend(
                    safe(declared_page_route(other)) + " parameter-compatible only"
                    for other in pages
                    if other != path and compatible_route(path, other)
                )
        if len(result) >= 5:
            break
    return result


class _Ancestors:
    """Walk from every match back to its Pages in one batch, or one at a time past the node limit."""

    def __init__(self, g: store.SourceGraph, matches: set[int], *, render: bool) -> None:
        self.g, self.render = g, render
        self.alternatives: set[int] = set()
        self.tentative: list[tuple[int, int]] = []
        self.reach = g.raw("render" if render else "backward", matches)
        self.batched = len(self.reach) <= g.max_nodes
        if self.batched:
            g.neighbors(self.reach, False)
            self.roots = g.roots(self.reach)
            self._note_unclear()

    def _note_unclear(self) -> None:
        self.alternatives = set().union(*self.g.alternatives.values())
        self.tentative = [(src, dst) for src, kind, dst in self.g.tentative if kind == "render"]

    def of(self, node: int) -> tuple[set[int], dict[int, str]]:
        """Return the definitions that lead to this one, and the Pages among them."""
        if self.batched:
            parents = self.g.bound({node}, self.reach, reverse=True, render=self.render)
            return parents, {r: self.roots[r] for r in parents if r in self.roots}
        parents = self.g.walk({node}, reverse=True, render=self.render)
        self._note_unclear()
        return parents, self.g.roots(parents)


class _Search:
    def __init__(self, run: Run, g: store.SourceGraph, phrase: str, terms: set[str]) -> None:
        self.run, self.g, self.phrase, self.terms = run, g, phrase, terms
        self.reasons: list[tuple[int, str]] = []
        self.grouped: dict[str, set[str]] = defaultdict(set)
        self.qualified: dict[int, tuple[int, int]] = {}
        self.ancestors: dict[int, set[int]] = {}
        self.primary = set[int]()
        self.uncertain = False

    def find(self) -> tuple[tuple[int, int] | None, list[str]]:
        run, g, terms = self.run, self.g, self.terms
        named = len(terms) > 1 and not terms & _ACTIONS
        if named:
            self.primary = _hits(run, terms, primary=True)
        matches = self.primary or _hits(run, terms, primary=False)
        self.uncertain = run.has_partial_gap()
        g.get(matches, headers=True)
        matches = {i for i in matches if g.nodes[i].item.name == self.phrase} or matches
        run.kept = ["Possible match " + safe(g.nodes[i].key) for i in sorted(matches)[:5]]
        above = _Ancestors(g, matches, render=bool(self.primary))
        for candidate in sorted(matches):
            self._consider(candidate, above)
        chosen = {child for child in self.qualified if not self._folded(child)}
        if len(chosen) == 1 and not self.uncertain:
            return self.qualified[chosen.pop()], []
        if self.primary:
            self._weaker_matches()
        return None, fmt.choices(_control_leads(run, terms), self.reasons, self.grouped)

    def _consider(self, candidate: int, above: _Ancestors) -> None:
        run, g = self.run, self.g
        parents, routes = above.of(candidate)
        self.ancestors[candidate] = parents
        run.note_unavailable(g, parents)
        key = safe(g.nodes[candidate].key)
        if candidate in above.alternatives:
            run.add_gap("Ambiguous search binding. Check a qualified definition.", flag="ambiguous")
            self.uncertain = True
        if not routes:
            if len(parents) > 1:
                self.uncertain = True
            elif self.primary:
                run.add_gap("No mapped render for " + key)
            self.reasons.append((0, "Unmapped lead " + key))
            return
        guessed = any(src in parents and dst in parents for src, dst in above.tentative)
        if len(routes) > 1 or parents & g.contested or guessed:
            self.uncertain = True
            run.add_gap("Ambiguous route or binding. Check a qualified definition.", flag="ambiguous")
        for root, path in routes.items():
            if len(routes) > 5 and g.nodes[candidate].item.name == self.phrase:
                self.grouped[key].add(fmt.choice(path, candidate in g.nodes[root].readers))
            else:
                self._score(candidate, root, path)

    def _score(self, candidate: int, root: int, path: str) -> None:
        """Rank a route by how many of the words its rendered components cover."""
        g, terms = self.g, self.terms
        branch = g.bound({root}, self.ancestors[candidate], render=True)
        covered = set().union(*(store.words(g.nodes[k].item.name) for k in branch))
        hit = store.words(g.nodes[candidate].item.name) & terms
        score = len(terms & covered) * 10 + len(hit) if self.primary or hit else 1
        tag = "name match" if hit else "path or alias lead"
        lead = f"{safe(declared_page_route(path))}  {safe(g.nodes[candidate].key)}  {tag}"
        self.reasons.append((-score, lead))
        if self.primary and terms <= covered:
            self.qualified[candidate] = root, candidate

    def _folded(self, child: int) -> bool:
        """Only fold descendants that have no independent path to a route."""
        above = self.ancestors[child]
        return any(
            not self.g.roots(self.g.bound({child}, above - {parent}, reverse=True, render=True))
            for parent in (above & self.qualified.keys()) - {child}
        )

    def _weaker_matches(self) -> None:
        run, g = self.run, self.g
        extra = _hits(run, self.terms, primary=False) - self.primary
        above = _Ancestors(g, extra, render=False)
        for candidate in sorted(extra):
            parents, routes = above.of(candidate)
            run.note_unavailable(g, parents)
            node = g.nodes[candidate]
            count = len(store.words(node.item.name) & self.terms)
            for path in routes.values():
                lead = f"{safe(declared_page_route(path))}  {safe(node.key)}  possible match"
                self.reasons.append((-count, lead))


def find_phrase(run: Run, g: store.SourceGraph, phrase: str) -> tuple[tuple[int, int] | None, list[str]]:
    """Return the route and definition that a phrase names, or the lines that ask for a choice."""
    if len(phrase) > 160:
        raise ValueError("Narrow the phrase")
    phrase = re.sub(r"(?i)^(?:generate\s+)?smoke tests?\s+(?:for\s+)?", "", phrase.strip())
    terms = store.words(phrase) - _FILLER
    if not terms or len(terms) > 8:
        return None, ["Specify a component, feature or control."]
    return _Search(run, g, phrase, terms).find()
