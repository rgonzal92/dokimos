"""Prove route inputs through scoped component references at link time."""

from collections.abc import Iterator

from dokimos.core.models import FrameMessage, Input
from dokimos.core.sanitize import readable, shown, shown_pattern
from dokimos.store.codemap_store import _lookup


def _resolve(state: _lookup.LinkState, src: int, ref: str, kind: str) -> int | None:
    file = state.files[src]
    if "#" in ref and not ref.startswith("."):
        return None
    hits = _lookup.candidates(state, file, ref, kind)
    if len(hits) == 1:
        dst = hits.pop()
        if not state.nodes[dst].ambiguous and (ref.startswith(".") or state.files[dst] == file):
            return dst
    return None


def _at(state: _lookup.LinkState, src: int, line: int) -> str:
    repo, path = state.files[src]
    return shown(f"{repo}:{path}:{line}")


def layout(state: _lookup.LinkState, idx: int, target: str) -> set[int] | None:
    route = state.nodes[idx]
    if not route.ambiguous and (parent := _resolve(state, idx, target, "render")) is not None:
        return {parent}
    state.links[idx].issues.append(f"unresolved route parent for {shown_pattern(route.name)}")
    return None


def _reader(state: _lookup.LinkState, route_id: int, item: Input) -> tuple[str, str]:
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
            return " → ".join(parts) + f" ({_at(state, dst, use.line)})", ""
        item, src = use, dst
    else:
        reason = "stopped after 6 components"
    target = shown(item.target.rpartition("#")[2] + "." + item.prop)
    return "", f"{reason} for {target} ({_at(state, src, item.line)})"


def _message(
    state: _lookup.LinkState, idx: int, item: Input, recv: FrameMessage, server: FrameMessage | None
) -> tuple[int | None, str]:
    if recv.issue:
        return None, recv.issue
    if state.nodes[idx].name not in recv.paths:
        return None, "route missing or ambiguous in frame configuration"
    if not server or server.config != recv.config or server.env != recv.env:
        return None, "parent origin configuration"
    src = _resolve(state, idx, recv.sender, "render")
    if src is None or not (post := state.nodes[src].frame) or post.config != recv.config:
        return None, "sender or target origin"
    factory = _resolve(state, src, post.factory, "call")
    if not factory or not state.nodes[factory].frame_factory:
        return None, "frame source"
    matcher = _resolve(state, src, post.matcher, "call")
    if (
        not matcher
        or not state.nodes[matcher].route_matcher
        or _resolve(state, idx, recv.matcher, "call") != matcher
        or post.route != recv.route
    ):
        return None, "route matcher"
    if post.fields != recv.fields or recv.state != item.state or item.field not in recv.checked:
        return None, "message fields or state"
    if item.field not in post.producers:
        return None, "sender value"
    ref, line = post.producers[item.field]
    if (producer := _resolve(state, src, ref, "call")) is None:
        return None, "sender call"
    return producer, (
        f"{shown(state.nodes[producer].name)} ({_at(state, src, line)}) → postMessage.{shown(item.field)} "
        f"({_at(state, src, post.line)}) → parent message ({_at(state, idx, recv.guard)}) "
        f"→ {shown(item.state + '.' + item.field)} ({_at(state, idx, recv.line)})"
    )


def _sources(state: _lookup.LinkState, idx: int, item: Input, server: FrameMessage | None) -> dict[int, str]:
    starts: dict[int, str] = {}
    issues = state.links[idx].issues
    if (
        item.state
        and (owner := _resolve(state, idx, item.parent, "render"))
        and (recv := state.nodes[owner].frame)
    ):
        producer, detail = _message(state, idx, item, recv, server)
        if producer is not None:
            starts[producer] = detail
        elif item.producer or item.field not in recv.fields or recv.issue:
            issues.append(f"unresolved frame message at {_at(state, idx, item.line)} — {detail}")
    if item.producer:
        producer = _resolve(state, idx, item.producer, "call")
        if producer is None:
            issues.append(f"unresolved input at {_at(state, idx, item.line)} — unverified producer")
        else:
            name = shown(state.nodes[producer].name)
            start = f"{name} → {shown(item.binding)} ({_at(state, idx, item.call_line)})"
            if item.state:
                start += " → initial state " + shown(item.state + "." + item.field)
            if producer in starts:
                start = starts[producer] + " or " + start
            starts[producer] = start
    return starts


def link(state: _lookup.LinkState) -> Iterator[tuple[int, int, str]]:
    gaps: dict[int, list[str]] = {}
    servers = {state.files[i][0]: state.nodes[i].frame for i in state.lookup["frame", "origin"]}
    for idx, route in state.nodes.items():
        if route.kind != "route" or route.ambiguous:
            continue
        for item in route.inputs:
            for producer, start in _sources(state, idx, item, servers.get(state.files[idx][0])).items():
                proof, stop = _reader(state, idx, item)
                if not proof:
                    message = f"unresolved input at {_at(state, idx, item.line)} — {stop}"
                    state.links[idx].issues.append(message)
                    gaps.setdefault(producer, []).append(message)
                    continue
                state.links[idx].readers[producer] = start + " → " + proof
                yield idx, producer, "reader"
    for producer, issues in gaps.items():
        extra = f" (+{len(issues) - 1} more)" if len(issues) > 1 else ""
        state.links[producer].issues.append("Gap: " + issues[0] + extra)
