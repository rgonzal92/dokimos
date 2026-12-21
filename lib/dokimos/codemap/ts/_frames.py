"""Recognize parent messages routed by a shared frame configuration."""

import json
import re
from collections import Counter

import msgspec
from ast_grep_py import SgNode

from dokimos.codemap.ts._behavior import properties
from dokimos.codemap.ts._inputs import _writes
from dokimos.codemap.ts._modules import Bindings, names
from dokimos.core.models import FrameMessage, Symbol


class _Frame(msgspec.Struct):
    origin: str
    paths: list[str]


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _routes(data: bytes, issues: list[str] | None = None) -> tuple[str, ...]:
    try:
        configs = msgspec.convert(json.loads(data, object_pairs_hook=_unique), type=dict[str, _Frame])
    except (ValueError, RecursionError):
        return ()
    origins = {c.origin for c in configs.values()}
    paths = [path for c in configs.values() for path in c.paths]
    if len(paths) > 128 or any(len(p) > 121 for p in paths):
        if issues is not None:
            if len(paths) > 128:
                issues.append("limit: frame routes exceed 128")
            if any(len(p) > 121 for p in paths):
                issues.append("limit: frame path exceeds 120 after slash")
        return ()
    if (
        len(origins) != len(configs)
        or any(not re.fullmatch(r"https?://[\w.-]+(?::\d{1,5})?", origin) for origin in origins)
        or len(paths) != len(set(paths))
        or any(not re.fullmatch(r"/[\w:/.-]{0,120}", path) for path in paths)
    ):
        return ()
    return tuple(paths)


def _fields(node: SgNode) -> tuple[str, ...]:
    children = [c for c in node.children() if c.is_named() and c.kind() != "comment"]
    if not all(
        c.kind() in {"shorthand_property_identifier", "shorthand_property_identifier_pattern"}
        for c in children
    ):
        return ()
    return tuple(sorted(c.text() for c in children))


def _sender(body: SgNode, b: Bindings) -> FrameMessage | None:
    frames = body.find(
        pattern="const [$F]=useState(()=>Object.entries($JSON).map(([$ID,$C])=>({$$$, ...$C,ref:$R})))"
    )
    active = body.find(pattern="const $A=$F.find($X=>$M($X.paths,$P))")
    render = body.find(pattern="return $F.map($X=>$MAKE($X.id,$X,$A===$X,$PROPS))")
    posts = body.find_all(pattern="$A.ref.current?.contentWindow?.postMessage($D,$A.origin)")
    if not frames or not active or not render or len(posts) != 1:
        return None
    props = properties(render["PROPS"])
    if props.keys() - {"ref", "className"} or len(props) != sum(
        c.is_named() for c in render["PROPS"].children()
    ):
        return None
    post = posts[0]
    fields = _fields(post["D"])
    config = b.configs.get(frames["JSON"].text())
    route = active["P"].text()
    writes = _writes(body.parent() or body)
    if (
        not config
        or render["A"].text() != active["A"].text()
        or render["F"].text() != frames["F"].text()
        or not (ref := props.get("ref"))
        or ref.text() != render["X"].text() + ".ref"
        or writes[active["A"].text()] != 1
        or writes[active["M"].text()]
        or writes[frames["JSON"].text()]
        or route not in fields
        or frames["F"].text() != active["F"].text()
        or active["A"].text() != post["A"].text()
        or frames.parent() != body
        or active.parent() != body
    ):
        return None
    msg = FrameMessage(
        config[0], post.range().start.line + 1, b.imports.get(active["M"].text(), ""), fields, route=route
    )
    msg.factory = b.imports.get(render["MAKE"].text(), "")
    _values(msg, post.ancestors()[1], post, b, writes)
    return msg


def _values(msg: FrameMessage, block: SgNode, post: SgNode, b: Bindings, writes: Counter[str]) -> None:
    owner = block.parent()
    if not owner or not (name := owner.field("name")) or not (scope := owner.parent()):
        return
    if not any(
        c["F"].text() == name.text() and c.ancestors()[1] == scope for c in scope.find_all(pattern="$F()")
    ):
        return
    counts = _writes(block)
    for call in block.find_all(pattern="const $V=$FN()"):
        var, fn = call["V"].text(), call["FN"].text()
        if (
            call.parent() == block
            and call.range().end.index <= post.range().start.index
            and var in msg.fields
            and counts[var] == 1
            and not writes[fn]
            and fn in b.imports
        ):
            msg.producers[var] = b.imports[fn], call.range().start.line + 1


def _server(root: SgNode, b: Bindings) -> FrameMessage | None:
    source = root.find(pattern="Object.values($JSON)")
    server = root.find(pattern="const $S={$$$,host:$H,$$$,port:$P,$$$}")
    origin = root.find(pattern="const $V=`http://${$S.host}:${$S.port}`")
    define = root.find(
        pattern="defineConfig({$$$,define:{$K:JSON.stringify($V)},$$$,server:{...$S,$$$},$$$})"
    )
    define = define or root.find(pattern="defineConfig({$$$,define:{$K:JSON.stringify($V)},server:{...$S}})")
    if (
        source
        and server
        and origin
        and define
        and (config := b.configs.get(source["JSON"].text()))
        and define["S"].text() == origin["S"].text() == server["S"].text()
        and server["H"].kind() == "string"
        and server["P"].kind() == "number"
        and define["V"].text() == origin["V"].text()
    ):
        return FrameMessage(config[0], define.range().start.line + 1, env=define["K"].text()[1:-1])
    return None


def _receive(body: SgNode, msg: FrameMessage, b: Bindings, config: str) -> None:
    msg.issue = "message listener"
    events = [
        n for n in body.find_all(pattern="window.addEventListener($K,$H)") if n["K"].text()[1:-1] == "message"
    ]
    if len(events) != 1:
        return
    event = events[0]
    block = event.ancestors()[1]
    handlers = [
        h
        for h in block.find_all(kind="function_declaration")
        if h.parent() == block and (key := h.field("name")) and key.text() == event["H"].text()
    ]
    if len(handlers) != 1 or not (handler := handlers[0].field("body")):
        return
    msg.issue = "parent or origin guard"
    guard = handler.find(
        pattern="if ($E.origin !== import.meta.env.$KEY || $E.source !== window.parent) return"
    )
    data = handler.find(pattern="const $FIELDS=$E.data ?? {}")
    if (
        not guard
        or not data
        or guard.parent() != handler
        or data.parent() != handler
        or data["E"].text() != guard["E"].text()
        or not (params := handlers[0].field("parameters"))
        or not re.fullmatch(
            r"\(\s*" + re.escape(guard["E"].text()) + r"(?:\s*:\s*MessageEvent)?\s*\)", params.text()
        )
        or guard.range().start.index >= data.range().start.index
    ):
        return
    msg.env = "import.meta.env." + guard["KEY"].text()
    msg.guard = guard.range().start.line + 1
    msg.fields = _fields(data["FIELDS"])
    _update(body, handler, msg, b, config)


def _update(body: SgNode, handler: SgNode, msg: FrameMessage, b: Bindings, config: str) -> None:
    msg.issue = "route guard"
    gates = [
        g
        for g in handler.find_all(pattern="if ($G) return")
        if g.parent() == handler and g["G"].text().startswith("!") and "&&" not in g["G"].text()
    ]
    gate = next((g for g in gates if g.find(pattern="!$M($C.paths,$P)")), None)
    if not gate:
        return
    msg.checked = tuple(n["V"].text() for n in gate.find_all(pattern="!$FN($V)"))
    gate = gate.find(pattern="!$M($C.paths,$P)")
    if not gate or gate["P"].text() not in msg.fields or gate["C"].text() != config:
        return
    msg.route = gate["P"].text()
    msg.matcher = b.imports.get(gate["M"].text(), "")
    msg.issue = "message fields or state update"
    state = body.find(pattern="const [$VAL,$SET]=useState($$$)")
    writes = _writes(body)
    counts = _writes(handler)
    if state and state.parent() == body and writes[state["SET"].text()] == 1 and not writes[gate["M"].text()]:
        updates = [
            n for n in handler.find_all(pattern="$SET($OBJ)") if n["SET"].text() == state["SET"].text()
        ]
        if (
            len(updates) == 1
            and updates[0].ancestors()[1] == handler
            and all(counts[name] == 1 for name in msg.fields)
            and _fields(updates[0]["OBJ"]) == msg.fields
            and updates[0].range().start.index > gate.range().end.index
        ):
            msg.state = state["VAL"].text()
            msg.line = updates[0].range().start.line + 1
            msg.issue = ""


def _receiver(root: SgNode, b: Bindings, components: dict[str, Symbol]) -> None:
    match = root.find(pattern="const $MOD=Object.values($JSON).find($X=>$X.origin===location.origin)")
    if not match or not (block := match.parent()):
        return
    branch = block.find(pattern="$MOD ? <$CHILD $C={$MOD} $$$/> : $ROLE && <$SENDER $$$/>")
    if (
        not branch
        or match["MOD"].text() != branch["MOD"].text()
        or not (child := components.get(branch["CHILD"].text()))
    ):
        return
    config, data = b.configs.get(match["JSON"].text(), ("", b""))
    tag = branch["SENDER"].text()
    writes = _writes(block.parent() or block)
    sender = "" if writes[tag] or writes[match["JSON"].text()] else b.imports.get(tag, "")
    child.frame = FrameMessage(
        config,
        branch.range().start.line + 1,
        sender=sender,
        paths=_routes(data, child.issues),
        issue="frame configuration",
    )
    for fn in root.find_all(kind="function_declaration"):
        if (name := fn.field("name")) and name.text() == child.name and (body := fn.field("body")):
            arg = fn.find(kind="object_pattern")
            if arg and branch["C"].text() in names(arg):
                _receive(body, child.frame, b, branch["C"].text())
    for issue in child.issues:
        if issue.startswith("limit: frame "):
            child.frame.issue = issue.removeprefix("limit: ")


def annotate(symbols: list[Symbol], root: SgNode, b: Bindings, path: str) -> list[Symbol]:
    if not b.configs and not any(s.kind == "route" and s.inputs for s in symbols):
        return symbols
    if path == "vite.config.ts" and (server := _server(root, b)):
        symbols.append(Symbol("frame", "origin", server.line, frame=server))
    components = {s.name: s for s in symbols if s.kind == "component"}
    if components:
        _receiver(root, b, components)
        for fn in root.find_all(kind="function_declaration"):
            if (
                (name := fn.field("name"))
                and (item := components.get(name.text()))
                and not item.frame
                and (body := fn.field("body"))
            ):
                item.frame = _sender(body, b)
    return symbols
