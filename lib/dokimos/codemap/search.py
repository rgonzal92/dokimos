"""Candidate discovery. Phrase matches never supply business expectations."""

import re

from dokimos.codemap.graph import Graph
from dokimos.store.evidence import PRIVATE
from dokimos.store.findings import normalize_route


def shown(text: str) -> str:
    if (
        not re.fullmatch(r"[\w.:#/-]{1,180}", text)
        or PRIVATE.search(text)
        or re.search(r"\d{6,}|[0-9a-fA-F]{16,}", text)
        or ".." in text
    ):
        return "[withheld]"
    return text


def shown_pattern(path: str) -> str:
    # Only admit literal alternatives and named route parameters through the same redaction checks.
    plain = re.sub(r"\(\w+(?:\|\w+)+\)|\{\w+(?::\w+)?\}", lambda m: re.sub(r"[()|{}]", "_", m[0]), path)
    return path if shown(plain) == plain else "[withheld]"


FILLER = {
    "a",
    "an",
    "the",
    "for",
    "to",
    "in",
    "on",
    "of",
    "when",
    "and",
    "with",
    "click",
    "open",
    "view",
    "select",
}
ACTIONS = {"save", "submit", "export", "delete", "cancel"}
VARIANTS = {
    "clicking": "click",
    "opening": "open",
    "selecting": "select",
    "viewing": "view",
    "signals": "signal",
    "saving": "save",
    "deleting": "delete",
    "submitting": "submit",
}


def words(value: str) -> set[str]:
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=\d)", " ", value)

    def singular(w: str) -> str:
        if w in VARIANTS:
            return VARIANTS[w]
        if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
            return w[:-1]
        return w

    return {singular(w) for w in re.findall(r"[^\W_]+", value.casefold())}


def pattern(path: str) -> str:
    if not re.fullmatch(r"/(?!/)[^?\\\s\x00-\x1f\x7f]{0,511}", path):
        raise ValueError("Expected a local pattern")
    return path


def compatible(a: str, b: str) -> bool:
    left = a.split("/")
    right = b.split("/")
    return len(left) == len(right) and all(
        x == y or x and y and (x.startswith(":") or y.startswith(":"))
        for x, y in zip(left, right, strict=True)
    )


def route(graph: Graph, path: str) -> tuple[set[int], list[str]]:
    pattern(path)
    conn = graph.conn
    notes: list[str] = []

    def roots(name: str) -> set[int]:
        return {
            r[0]
            for r in conn.execute(
                """SELECT node_id FROM pages JOIN page_nodes USING(page_id)
                                              WHERE route_pattern=? LIMIT 101""",
                (name,),
            )
        }

    found = roots(path)
    if found:
        return found, notes
    normalized = normalize_route(path)
    if "#" in path:
        notes.append("Fragment not mapped separately.")
        path = path.split("#", 1)[0]
        normalized = normalize_route(path)
    candidates = {path, normalized}
    samples = conn.execute(
        "SELECT route_pattern,sample_path FROM route_samples ORDER BY route_pattern,sample_path LIMIT 2001"
    ).fetchall()
    if len(samples) > 2000:
        graph.gaps.add("partial sample scan")
    candidates.update(p for p, sample in samples if sample == path)
    for candidate in sorted(candidates):
        found.update(roots(candidate))
    if found and len(samples) <= 2000:
        return found, notes
    rows = conn.execute("SELECT route_pattern FROM pages ORDER BY route_pattern LIMIT 2001").fetchall()
    if len(rows) > 2000:
        graph.gaps.add("partial pattern scan")
    for (p,) in rows:
        if p == normalized:
            notes.append("Saved Page without a source root. Effects unknown.")
        elif compatible(p, normalized):
            notes.append("Possible parameter match " + shown(normalize_route(p)) + " (separate Page)")
        elif path.endswith(p) and p != "/":
            notes.append("Parent unknown " + shown(normalize_route(p)))
    return set(), notes


def search_ids(g: Graph, terms: set[str], primary: bool) -> set[int]:
    # Split names occur in FTS terms along with paths. Check the actual name before LIMIT.
    g.conn.create_function("coverage", 1, lambda name: len(words(name) & terms), deterministic=True)
    query = " OR ".join(f'"{term}"' for term in sorted(terms))
    if primary:
        rows = g.conn.execute(
            """SELECT n.node_id FROM code_fts JOIN code_nodes n ON code_fts.rowid=n.node_id
              WHERE code_fts MATCH ? AND n.kind='component' AND coverage(n.name)>=2
              ORDER BY n.repo_id,n.rel_path,n.name LIMIT 101""",
            (query,),
        ).fetchall()
    else:
        sql = """SELECT n.node_id FROM code_fts JOIN code_nodes n ON code_fts.rowid=n.node_id
              WHERE code_fts MATCH ?
              AND n.kind NOT IN ('unresolved','guard','storage_key','flag','query_param')
              AND (? OR coverage(n.name)>0 OR EXISTS(
                SELECT 1 FROM json_each(CASE WHEN length(n.attrs) BETWEEN 1 AND 65536 THEN n.attrs END,
                '$.aliases') WHERE coverage(value)>0))
              ORDER BY coverage(n.name) DESC,n.repo_id,n.rel_path,n.kind,n.name LIMIT 101"""
        hits = g.conn.execute(sql, (query, False)).fetchall()
        rows = hits or g.conn.execute(sql, (query, True)).fetchall()
    found = [r[0] for r in rows]
    if len(found) > 100:
        g.gaps.add("partial: additional search hits omitted")
    return set(found[:100])


def controls(g: Graph, terms: set[str]) -> list[str]:
    rows = g.conn.execute("""SELECT route_pattern,intent,test_id,aria_name FROM pages p
       CROSS JOIN locator_cache l ON l.page_id=p.page_id ORDER BY route_pattern,intent LIMIT 5001""")
    result = []
    for i, (path, intent, test_id, label) in enumerate(rows):
        if i == 5000:
            g.gaps.add("partial control scan")
            break
        if terms <= words(" ".join([intent, test_id or "", label or ""])):
            result.append(shown(normalize_route(path)) + " saved control, effects unknown")
            if ":" in path:
                for (other,) in g.conn.execute(
                    "SELECT route_pattern FROM pages ORDER BY route_pattern LIMIT 2000"
                ):
                    if other != path and compatible(path, other):
                        result.append(shown(normalize_route(other)) + " parameter-compatible only")
        if len(result) >= 5:
            break
    return result


def note_unavailable(g: Graph, keys: set[int]) -> None:
    for idx in g.unavailable.keys() & keys:
        node = g.nodes[idx]
        g.gaps.add(
            f"partial: {g.unavailable[idx]} for {shown(node.item.kind)} at {shown(node.site)}. "
            "Route and conditions unverified, conflict checks incomplete. Check source."
        )


def find(g: Graph, phrase: str) -> tuple[tuple[int, int] | None, list[str]]:
    if len(phrase) > 160:
        raise ValueError("Narrow the phrase")
    phrase = re.sub(r"(?i)^(?:generate\s+)?smoke tests?\s+(?:for\s+)?", "", phrase.strip())
    terms = words(phrase) - FILLER
    if not terms or len(terms) > 8:
        return None, ["Specify a component, feature or control."]
    primary = search_ids(g, terms, True) if len(terms) > 1 and not terms & ACTIONS else set()
    matches = primary or search_ids(g, terms, False)
    reasons: list[tuple[int, str]] = []
    qualified: dict[int, int] = {}
    ancestors: dict[int, set[int]] = {}
    uncertain = any(warning.startswith("partial:") for warning in g.gaps)
    g.get(matches, headers=True)
    g.kept = ["Possible match " + shown(g.nodes[i].key) for i in sorted(matches)[:5]]
    for candidate in sorted(matches):
        parents = g.walk({candidate}, reverse=True, render=bool(primary))
        note_unavailable(g, parents)
        ancestors[candidate] = parents
        node = g.nodes[candidate]
        routes = g.roots(parents)
        if any(candidate in group for group in g.alternatives.values()):
            g.gaps.add("Ambiguous search binding. Check a qualified definition.")
            uncertain = True
        if not routes:
            if len(parents) > 1:
                uncertain = True
            elif primary:
                g.gaps.add("No mapped render for " + shown(node.key))
            reasons.append((0, "Unmapped lead " + shown(node.key)))
            continue
        if (
            len(routes) > 1
            or parents & g.contested
            or any(kind == "render" and src in parents and dst in parents for src, kind, dst in g.tentative)
        ):
            uncertain = True
            g.gaps.add("Ambiguous route or binding. Check a qualified definition.")
        for root, path in routes.items():
            branch = {root}
            for idx in _descend(g, root, parents):
                branch.add(idx)
            covered = set().union(*(words(g.nodes[k].item.name) for k in branch))
            hit = words(node.item.name) & terms
            score = len(terms & covered) * 10 + len(hit)
            if not primary and not hit:
                score = 1
            reasons.append(
                (
                    -score,
                    f"{shown(normalize_route(path))}  {shown(node.key)}  "
                    + ("name match" if hit else "path or alias lead"),
                )
            )
            if primary and terms <= covered:
                qualified[candidate] = root
    # Only fold descendants that have no independent path to a route.
    choices = set(qualified)
    for child in qualified:
        for parent in (ancestors[child] & qualified.keys()) - {child}:
            reachable = set()
            todo = [child]
            for k in todo:
                if k == parent or k in reachable:
                    continue
                reachable.add(k)
                todo.extend(n for kind, n in g.parents[k] if kind == "render")
            if parent in ancestors[child] and not g.roots(reachable):
                choices.discard(child)
    if len(choices) == 1 and not uncertain:
        focus = next(iter(choices))
        return (qualified[focus], focus), []
    if primary:
        reasons.extend(fallback(g, terms, primary))
    leads = [s for _, s in sorted(reasons)]
    leads = controls(g, terms) + leads
    if not leads:
        return None, ["No match in indexed vocabulary. Check a name or route."]
    return None, ["Choose a Page or definition."] + list(dict.fromkeys(leads))[:5]


def fallback(g: Graph, terms: set[str], exclude: set[int]) -> list[tuple[int, str]]:
    leads = []
    for candidate in sorted(search_ids(g, terms, False) - exclude):
        parents = g.walk({candidate}, reverse=True)
        node = g.nodes[candidate]
        note_unavailable(g, parents)
        for path in g.roots(parents).values():
            leads.append(
                (
                    -len(words(node.item.name) & terms),
                    f"{shown(normalize_route(path))}  {shown(node.key)}  possible match",
                )
            )
    return leads


def _descend(g: Graph, root: int, allowed: set[int]) -> set[int]:
    seen = {root}
    todo = [root]
    for k in todo:
        for kind, target in g.out[k]:
            if kind == "render" and target in allowed and target not in seen:
                seen.add(target)
                todo.append(target)
    return seen
