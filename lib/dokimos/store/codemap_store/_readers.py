"""Prove route inputs through scoped component references at link time."""

from collections.abc import Iterator

from dokimos.core.models import Input
from dokimos.core.sanitize import readable, shown
from dokimos.store import codemap_store as store


def _resolve(state: "store._LinkState", src: int, ref: str, kind: str) -> int | None:
    file = state.files[src]
    if "#" in ref and not ref.startswith("."):
        return None
    hits = store._candidates(state, file, ref, kind)
    if len(hits) == 1:
        dst = hits.pop()
        if not state.nodes[dst].ambiguous and (ref.startswith(".") or state.files[dst] == file):
            return dst
    return None


def _at(state: "store._LinkState", src: int, line: int) -> str:
    repo, path = state.files[src]
    return shown(f"{repo}:{path}:{line}")


def reader(state: "store._LinkState", route_id: int, item: Input, stops: list[str] | None = None) -> str:
    parts = []
    src = route_id
    for _ in range(6):
        if item.uncertain:
            reason = "binding may be overridden"
            break
        dst = _resolve(state, src, item.target, "render")
        if dst is None:
            reason = "unverified component"
            break
        child = state.nodes[dst]
        uses = (u for u in child.inputs if u.field == item.prop)
        use = min(uses, key=lambda u: bool(u.target), default=None)
        if use is None:
            reason = "no verified read"
            break
        parts.append(f"{shown(child.name)}.{shown(item.prop)} ({_at(state, src, item.line)})")
        parts.append(readable(use.binding) or "[withheld]")
        if not use.target:
            return " → ".join(parts) + f" ({_at(state, dst, use.line)})"
        item, src = use, dst
    else:
        reason = "stopped after 6 components"
    if stops is not None:
        target = shown(item.target.rpartition("#")[2] + "." + item.prop)
        stops.append(f"{reason} for {target} ({_at(state, src, item.line)})")
    return ""


def link(state: "store._LinkState") -> Iterator[tuple[int, int, str]]:
    gaps: dict[int, list[str]] = {}
    for idx, route in state.nodes.items():
        if route.kind != "route" or route.ambiguous:
            continue
        for item in route.inputs:
            if not item.producer:
                continue
            producer = _resolve(state, idx, item.producer, "call")
            stops: list[str] = []
            if producer is None or not (proof := reader(state, idx, item, stops)):
                reason = stops[0] if stops else "unverified producer"
                message = f"unresolved input at {_at(state, idx, item.line)} — {reason}"
                state.links[idx].issues.append(message)
                if producer is not None:
                    gaps.setdefault(producer, []).append(message)
                continue
            name = shown(state.nodes[producer].name)
            start = f"{name} → {shown(item.binding)} ({_at(state, idx, item.call_line)})"
            if item.state:
                start += " → initial state " + shown(item.state + "." + item.field)
            state.links[idx].readers[producer] = start + " → " + proof
            yield idx, producer, "reader"
    for producer, issues in gaps.items():
        extra = f" (+{len(issues) - 1} more)" if len(issues) > 1 else ""
        state.links[producer].issues.append("Gap: " + issues[0] + extra)
