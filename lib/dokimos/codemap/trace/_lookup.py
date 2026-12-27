"""Answer one Trace request: a route, phrase, setting, reviewed criterion or cited proof."""

import re

import msgspec

from dokimos.codemap.trace import _format as fmt
from dokimos.codemap.trace._explain import Explanation
from dokimos.codemap.trace._routes import choices, endpoint_lines, find_route, select_focus
from dokimos.codemap.trace._run import Run
from dokimos.codemap.trace._search import find_phrase
from dokimos.core.endpoints import declared_page_route
from dokimos.core.models import WEB_STORAGE
from dokimos.core.sanitize import describe_effect
from dokimos.core.sanitize import shown as safe
from dokimos.store import codemap_store as store
from dokimos.store import db


def phrase(run: Run, g: store.SourceGraph, text: str) -> tuple[list[str], bool]:
    run.stage = "phrase search"
    match, candidates = find_phrase(run, g, text)
    if not match:
        return candidates, True
    report = Explanation(run, g)
    report.include(*match)
    report.head.append("Name-based selection. Weaker matches omitted.")
    return report.render(), False


def route(run: Run, g: store.SourceGraph, target: str, focus: str | None) -> tuple[list[str], bool]:
    if re.fullmatch(r"[A-Za-z_$][\w.$]*", target):
        return [
            "Trace expects a route beginning with /. For a symbol use find -- NAME or impact -- NAME.",
            "To follow a definition on a known route, use trace --focus NAME -- /route.",
        ], True
    roots, notes = find_route(run, g, target)
    if len(roots) == 1:
        return _route(run, g, roots.pop(), notes, focus)
    if not roots and not focus and (lines := endpoint_lines(run, g, target)):
        return ["Saved HTTP actions and possible callers. Runtime routing unverified.", *notes, *lines], False
    if len(roots) > 5:
        run.add_gap("partial: additional roots omitted", tier=0)
    g.get(roots, headers=True)
    leads = sorted(safe(g.nodes[i].key) for i in roots)
    missing = "No source root. Check nested routes or refresh."
    return ["Competing roots. Check the definition." if roots else missing, *leads[:5], *notes], True


def _route(
    run: Run, g: store.SourceGraph, root: int, notes: list[str], focus: str | None
) -> tuple[list[str], bool]:
    report = Explanation(run, g)
    run.stage = "page"
    g.get({root})
    run.note_unavailable(g, {root})
    run.kept = [f"Saved {fmt.title(g.nodes[root].item)} ({safe(g.nodes[root].site)})"]
    report.head.extend(notes)
    if focus:
        selected = select_focus(run, g, root, focus)
        if isinstance(selected, list):
            return selected, True
        report.include(root, *selected)
    else:
        run.kept.extend("Possible " + lead for lead in choices(g, g.raw("forward", {root}, 6)))
        report.include(root)
    return report.render(), False


def _possible_guards(report: Explanation, key: str) -> None:
    run, g = report.run, report.g
    raw = db.meta(run.conn, "knowledge:guard:" + key)
    hits = msgspec.json.decode(raw, type=list[tuple[int, int]]) if raw else []
    if len(hits) > 5:
        run.add_gap("partial: additional possible guards omitted. Check a component.", tier=0)
    elif len(hits) > 1:
        run.add_gap("Multiple possible guards. Check each owner separately.", flag="competing")
    g.get(i for i, _ in hits[:5])
    for idx, slot in hits[:5]:
        node = g.nodes[idx]
        if idx in g.unavailable:
            run.add_gap(
                f"partial: {g.unavailable[idx]} for guard at {safe(node.site)}. Check source.", tier=0
            )
            continue
        if slot == -1 and node.item.kind == "guard_site" and node.item.name == key:
            run.add_gap("Possible guard, no effect found at " + safe(node.site))
            continue
        if node.item.ambiguous or not 0 <= slot < len(node.item.effects):
            run.add_gap("Ambiguous guard owner at " + safe(node.site), flag="ambiguous")
            continue
        effect = node.item.effects[slot]
        if key not in effect.guards:
            raise ValueError("Invalid guard index")
        detail, _ = describe_effect(effect)
        site = safe(node.repo + ":" + node.path)
        report.head.append(f"Possible guard {safe(node.item.name)} {detail} ({site}:{effect.line})")
    run.kept = report.head.copy()


def _dependents(run: Run, key: str) -> set[str]:
    """Subjects of approved or declared claims that depend on this one, directly or not."""
    affected = {key}
    while True:
        more = {
            f.subject
            for e, label in run.entries
            if label not in {store.OBSERVED, store.CODE_LEAD}
            and ((f := e.fact).links_target() and f.target in affected or f.when and f.when.keys() & affected)
        }
        if more <= affected:
            return affected - {key}
        affected.update(more)
        run.check()


def criterion(run: Run, g: store.SourceGraph, key: str) -> list[str]:
    for entry, label in run.entries:
        if entry.fact.general and entry.spec.id == key:
            return [store.format_claim(entry, label)]
    store.check_label(key)
    entries = [e for e, label in run.entries if label == "expected" and e.spec.id == key]
    if len(entries) != 1:
        return ["No active reviewed criterion."]
    return subject(run, g, entries[0].fact.subject, reviewed=True)


def subject(run: Run, g: store.SourceGraph, key: str, *, reviewed: bool = False) -> list[str]:
    report = Explanation(run, g)
    if not reviewed:
        store.check_label(key)
    if "#" in key:
        starts = g.named(key)
        report.sites.add(key)
    else:
        names = [key] if reviewed else [key, *(f"{area}:{key}" for area in WEB_STORAGE)]
        links = {name: g.setting(name) for name in names}
        report.keys.update({name for name in names if links[name]} or {key})
        starts = {idx for group in links.values() for idx, _ in group}
        if not reviewed and "." in key:
            _possible_guards(report, key)
        elif not reviewed and not starts:
            report.head.append(
                "A display field or column may have no setting. Try a dotted name or component."
            )
        for name in _dependents(run, key):
            if "#" in name:
                starts.update(g.named(name))
                report.sites.add(name)
            else:
                starts.update(i for i, _ in g.setting(name))
                report.keys.add(name)
    roots = report.consumers(starts)
    tag = "Possible Page " if report.nodes & g.unavailable.keys() else "Related Page "
    for root, path in sorted(roots.items(), key=lambda pair: pair[1]):
        report.head.append(f"{tag}{safe(declared_page_route(path))} ({safe(g.nodes[root].site)})")
    if starts:
        report.refs.add(report.citation(min((g.nodes[i] for i in starts), key=lambda n: n.key)))
    return report.render()


def proof_lines(run: Run, g: store.SourceGraph, ref: str, page: int) -> list[str]:
    generation, _, selector = ref.partition(".")
    kind, _, key = selector.partition(":")
    if not generation or generation != g.generation[:12] or page < 1:
        raise ValueError("Expired proof")
    found = g.named(key)
    g.get(found)
    chosen = {i for i in found if g.nodes[i].item.kind == kind}
    if len(chosen) != 1:
        raise ValueError("Invalid citation")
    report = Explanation(run, g)
    run.add_gap("Parent conditions and permissions unverified.")
    report.nodes = g.walk(chosen)
    report.render()
    if not report.proof:
        raise ValueError("Invalid page")
    lines = fmt.proof_page(report.proof, page, run.budget.options())
    node = g.nodes[chosen.pop()]
    digest = db.source_digest(run.conn, node.repo, node.path) or "unknown"
    lines[0] += f" · cited source digest {digest}"
    return lines
