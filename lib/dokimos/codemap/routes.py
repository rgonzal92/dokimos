"""Read route properties at their own syntax level, never from nested expressions."""

import re
from collections.abc import Iterator

from ast_grep_py import SgNode

from dokimos.codemap import behavior


def unwrap(node: SgNode) -> SgNode:
    while node.kind() in {"jsx_expression", "parenthesized_expression"}:
        values = [c for c in node.children() if c.is_named() and c.kind() != "comment"]
        if len(values) != 1:
            break
        node = values[0]
    return node


def properties(node: SgNode) -> dict[str, SgNode]:
    result = {}
    for child in node.children():
        if child.kind() == "pair":
            key, value = child.field("key"), child.field("value")
        elif child.kind() == "jsx_attribute":
            key, value = child.children()[0], child.children()[-1]
        else:
            continue
        if key and value:
            result[key.text().strip("'\"")] = unwrap(value)
    return result


def destinations(node: SgNode, condition: str = "") -> Iterator[tuple[str, str]]:
    node = unwrap(node)
    if node.kind() == "ternary_expression":
        test = behavior.expression(node.field("condition"))
        for field, when in (("consequence", test), ("alternative", f"!({test})")):
            if branch := node.field(field):
                yield from destinations(branch, " && ".join(filter(None, (condition, when))))
        return
    if node.kind() == "jsx_element":
        node = node.children()[0]
    if node.kind() in {"jsx_opening_element", "jsx_self_closing_element"}:
        node = node.field("name") or node
    if node.kind() == "identifier" and re.fullmatch(r"[A-Z]\w*", node.text()):
        yield node.text(), condition


def forwarding(fn: SgNode) -> tuple[str, str] | None:
    """Recognize only wrappers forwarding both the path and the supplied component."""
    params = fn.field("parameters")
    body = fn.field("body")
    if not params or not body:
        return None
    match = re.fullmatch(r"\(\s*\{\s*component\s*:\s*([A-Z]\w*)\s*,\s*\.\.\.(\w+)\s*}\s*\)", params.text())
    if not match:
        return None
    tags = body.find_all(kind="jsx_self_closing_element")
    routes = [n for n in tags if (tag := n.field("name")) and tag.text() == "Route"]
    if len(routes) != 1:
        return None
    inner = routes[0]
    parent = inner.parent()
    while parent and parent.kind() == "parenthesized_expression":
        parent = parent.parent()
    if not parent or parent.kind() not in {"return_statement", "arrow_function"}:
        return None
    spreads = [c for c in inner.children() if c.kind() == "jsx_expression"]
    props = properties(inner)
    if (
        len(spreads) != 1
        or re.sub(r"\s+", "", spreads[0].text()) != "{..." + match[2] + "}"
        or "path" in props
    ):
        return None
    render = props.get("render")
    if not render or render.kind() != "arrow_function":
        return None
    children = render.find_all(kind="jsx_self_closing_element")
    targets = [n for n in children if (tag := n.field("name")) and tag.text() == match[1]]
    if len(targets) != 1:
        return None
    redirect = ""
    for tag in children:
        if (name := tag.field("name")) and name.text() == "Redirect" and (to := properties(tag).get("to")):
            target = properties(to).get("pathname", to)
            if (
                target.kind() == "string"
                and re.fullmatch(r"/[a-zA-Z][\w/-]{0,80}", target.text()[1:-1])
                and not behavior.PRIVATE.search(target.text())
            ):
                redirect = target.text()[1:-1]
    return behavior.conditions(targets[0], render, set()), redirect


def route(
    node: SgNode, wrappers: dict[str, tuple[str, str]]
) -> tuple[str, list[tuple[str, str]], str] | None:
    tag = node.field("name")
    wrapper = wrappers.get(tag.text()) if tag else None
    if node.kind() != "object" and (not tag or tag.text() != "Route" and not wrapper):
        return None
    props = properties(node)
    path = props.get("path")
    component = props.get("component") or props.get("Component") or props.get("element")
    if not path or path.kind() != "string" or not component or len(path.text()) <= 2:
        return None
    scope = next(
        (
            p
            for p in node.ancestors()
            if p.kind()
            in {"function_declaration", "arrow_function", "function_expression", "method_definition"}
        ),
        None,
    )
    when = behavior.conditions(node, scope, set())
    note = ""
    if wrapper:
        when = " && ".join(filter(None, (when, wrapper[0])))
        note = "wrapped component, permission unverified"
        if wrapper[1]:
            note += ", possible redirect " + wrapper[1]
    branches = list(destinations(component, when))
    return ("/" + path.text()[1:-1].lstrip("/"), branches, note) if branches else None
