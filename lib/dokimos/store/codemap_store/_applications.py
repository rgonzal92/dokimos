"""Keep unqualified documents and service references in one application."""

import sqlite3
from collections import defaultdict

from dokimos.core.endpoints import matches
from dokimos.store.codemap_store import _lookup


class Applications:
    def __init__(self, conn: sqlite3.Connection, state: _lookup.LinkState) -> None:
        self.state = state
        roles = dict(conn.execute("SELECT repo_id,role FROM repos WHERE role!='tests'"))
        front = [key for key in roles if roles[key] == "frontend"]
        back = [key for key in roles if roles[key] == "backend"]
        self.pair = {front[0]: back[0]} if len(back) == len(front) == 1 else {}
        self.schemas = {api: web for web, api in self.pair.items()}
        self.templates: dict[tuple[int, str | None], list[int]] = defaultdict(list)
        self.cache: dict[str, set[int]] = {}
        for i, s in state.nodes.items():
            if s.kind == "api" and "{" in s.name:
                segs = s.name.partition(" ")[0].casefold().split("/")
                first = segs[1] if len(segs) > 1 and "{" not in segs[1] else None
                self.templates[len(segs), first].append(i)

    def _scope(self, idx: int, pool: set[int], kind: str) -> set[int]:
        files = self.state.files
        repo = files[idx][0]
        targets = {i for i in pool if files[i][0] == repo}
        if not targets and kind != "operation":
            other = self.pair.get(repo) or (self.schemas.get(repo) if kind == "input" else None)
            targets = {i for i in pool if files[i][0] == other}
        if pool and not targets:
            self.state.links[idx].issues.append("unverified application for " + kind)
        return targets

    def named(self, idx: int, kind: str, name: str) -> set[int]:
        pool = self.state.lookup.get((kind, name.lower()), set())
        if kind == "resolver":
            pool = {i for i in pool if any(a.lower() == name.lower() for a in self.state.nodes[i].aliases)}
        targets = self._scope(idx, pool, kind)
        if kind == "operation" and len(targets) > 1:
            self.state.links[idx].issues.append("ambiguous document")
            return set()
        return targets

    def endpoints(self, idx: int, target: str) -> set[int]:
        targets: set[int] = set()
        if not target.startswith("/"):
            return targets
        pool = self.state.lookup.get(("api", target.lower()))
        if not pool:
            folded = target.casefold()
            pool = self.cache.get(folded)
            if pool is None:
                segs = folded.split("/")
                cand = self.templates.get((len(segs), segs[1] if len(segs) > 1 else None), ())
                wild = self.templates.get((len(segs), None), ())
                pool = {i for i in (*cand, *wild) if matches(self.state.nodes[i].name, target)}
                self.cache[folded] = pool
        if not pool:
            return targets
        nodes = self.state.nodes
        for verb in {e.value for e in nodes[idx].effects if e.action == "requests" and e.subject == target}:
            actions = self._scope(idx, {i for i in pool if nodes[i].category == verb}, "endpoint")
            if len(actions) == 1 and not nodes[next(iter(actions))].ambiguous:
                targets.update(actions)
            elif actions:
                self.state.links[idx].issues.append("endpoint method ambiguous")
        return targets
