"""Internal local-effect and route extraction helpers for the JS/TS analyzer."""

import re
from collections.abc import Callable, Iterator

from ast_grep_py import SgNode

from dokimos.core.models import WEB_STORAGE, Effect, Symbol, package_import
from dokimos.core.sanitize import LONG_NUM, PRIVATE, literal, private

IDENT = re.compile(r"[A-Za-z_][\w.]{0,79}")
_MEMBER = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+", re.ASCII)
_SMALL_NUM = re.compile(r"\d{1,4}")
_SETTER = re.compile(r"set[A-Z]\w*")
_EVENT_ATTR = re.compile(r"on[A-Z]\w*=")
_STOP_KINDS = frozenset(
    "arrow_function function_expression function_declaration method_definition "
    "generator_function generator_function_declaration class_declaration".split()
)
_EXIT_CONTAINERS = frozenset(
    "statement_block if_statement else_clause switch_statement switch_body "
    "switch_case switch_default try_statement catch_clause finally_clause "
    "for_statement for_in_statement while_statement do_statement "
    "labeled_statement with_statement".split()
)
_OPAQUE_KINDS = frozenset(
    "switch_case switch_default for_statement for_in_statement "
    "do_statement while_statement catch_clause".split()
)
_OWNER_KINDS = frozenset({"function_declaration", "class_declaration", "variable_declarator"})
_STORAGE = {prefix + name for prefix in ("", "window.") for name in WEB_STORAGE}
STORAGE_READ = {f"{name}.getItem" for name in _STORAGE}
STORAGE_WRITE = {f"{name}.setItem" for name in _STORAGE}
READ = STORAGE_READ | {
    "useFeatureFlag",
    "useFlag",
    "readSetting",
    "getSetting",
    "settings.get",
    "hasPermission",
}
WRITE = STORAGE_WRITE | {"writeSetting", "setSetting", "settings.set"}
_EQUALITY = {"==", "===", "!=", "!=="}
OPS = {"&&", "||", "??", "==", "===", "!=", "!==", ">", "<", "<=", ">="}

type _BlockCache = dict[int, dict[tuple[int, int], tuple[tuple[str, ...], frozenset[str]]]]


def identifier(text: str) -> str:
    return text if IDENT.fullmatch(text) and not PRIVATE.search(text) else "?"


def arguments(node: SgNode) -> list[SgNode]:
    args = node.field("arguments")
    return [child for child in args.children() if child.is_named()] if args else []


def key(node: SgNode) -> str:
    args = arguments(node)
    if args and args[0].kind() in {"string", "template_string"}:
        name = args[0].text()[1:-1]
        if re.fullmatch(r"[\w.-]{1,80}", name) and not private(name):
            return name
    return "?"


def expression(node: SgNode | None, depth: int = 0, members: set[str] | None = None) -> str:
    """Only reconstruct known operators, identifiers and small safe scalar literals."""
    if not node or depth >= 12:
        return "?"
    kind = node.kind()
    if kind in {"identifier", "member_expression", "true", "false", "null", "undefined"}:
        text = identifier(node.text())
        if (
            members is not None
            and kind == "member_expression"
            and len(text) <= 64
            and _MEMBER.fullmatch(text)
            and not LONG_NUM.search(text)
        ):
            members.add(text)
        return text
    if kind == "number" and _SMALL_NUM.fullmatch(node.text()):
        return node.text()
    if kind == "call_expression" and (fn := node.field("function")) and fn.text() in READ:
        return f"{fn.text()}({key(node)})"
    if kind == "parenthesized_expression" and len(node.children()) == 3:
        return expression(node.children()[1], depth + 1, members)
    if kind == "binary_expression" and (op := node.field("operator")) and op.text() in OPS:
        sides = [node.field("left"), node.field("right")]
        values = [side.text()[1:-1] if side and side.kind() == "string" else None for side in sides]
        texts = [
            "" if value is not None else expression(side, depth + 1, members)
            for side, value in zip(sides, values, strict=True)
        ]
        # A compared value shows only beside a role- or state-like field that shows, so
        # `authToken === "abc"` and `user.name === "alice"` stay hidden.
        if op.text() in _EQUALITY and "?" not in "".join(texts):
            field = "".join(texts)
            texts = [text or literal(value or "", field) for text, value in zip(texts, values, strict=True)]
        left, right = (text or "?" for text in texts)
        return f"({left} {op.text()} {right})" if len(left) + len(right) < 160 else "?"
    if kind == "unary_expression" and (arg := node.field("argument")):
        operator = node.children()[0].text()
        if operator == "!":
            return "!" + expression(arg, depth + 1, members)
        if operator == "-" and arg.kind() == "number" and _SMALL_NUM.fullmatch(arg.text()):
            return "-" + arg.text()
    return "?"


def direct_exit(node: SgNode) -> bool:
    # A callback's exit cannot stop the enclosing render; only compound statements can hold exits.
    kind = node.kind()
    if kind in {"return_statement", "throw_statement"}:
        return True
    if kind not in _EXIT_CONTAINERS:
        return False
    todo = [node]
    for child in todo:
        ck = child.kind()
        if ck in {"return_statement", "throw_statement"}:
            return True
        if ck in _EXIT_CONTAINERS:
            todo.extend(n for n in child.children() if n.is_named())
    return False


def block_exit_step(sibling: SgNode, acc_parts: list[str], acc_members: set[str]) -> None:
    if sibling.kind() != "if_statement":
        if direct_exit(sibling):
            acc_parts.append("?")
        return
    exits = []
    for branch in (sibling.field("consequence"), sibling.field("alternative")):
        if branch and branch.kind() == "else_clause":
            branch = branch.children()[-1]
        last = branch
        if branch and branch.kind() == "statement_block":
            body = [n for n in branch.children() if n.is_named() and n.kind() != "comment"]
            last = body[-1] if body else None
        exiting = bool(last and last.kind() in {"return_statement", "throw_statement"})
        if branch and not exiting and direct_exit(branch):
            acc_parts.append("?")
        exits.append(exiting)
    if any(exits):
        cond = expression(sibling.field("condition"), members=acc_members)
        acc_parts.append("?" if all(exits) else f"!({cond})" if exits[0] else cond)


def _block_prefixes(block: SgNode) -> dict[tuple[int, int], tuple[tuple[str, ...], frozenset[str]]]:
    prefixes: dict[tuple[int, int], tuple[tuple[str, ...], frozenset[str]]] = {}
    acc_parts: list[str] = []
    acc_members: set[str] = set()
    for sibling in block.children():
        span = sibling.range()
        prefixes[span.start.index, span.end.index] = (tuple(acc_parts), frozenset(acc_members))
        block_exit_step(sibling, acc_parts, acc_members)
    return prefixes


def conditions(
    node: SgNode, owner: SgNode | None, members: set[str], blocks: _BlockCache | None = None
) -> str:
    parts = []
    for parent in node.ancestors():
        if parent == owner:
            break
        kind = parent.kind()
        if kind in {"ternary_expression", "if_statement"}:
            if node in (parent.field("consequence"), parent.field("alternative")):
                cond = expression(parent.field("condition"), members=members)
                parts.append(cond if node == parent.field("consequence") else f"!({cond})")
        elif kind == "binary_expression" and node == parent.field("right"):
            operator = parent.field("operator")
            if operator and operator.text() in {"&&", "||", "??"}:
                left = expression(parent.field("left"), members=members)
                parts.append({"&&": left, "||": f"!({left})", "??": f"nullish({left})"}[operator.text()])
        elif kind == "statement_block":
            key_idx = parent.range().start.index
            prefixes = blocks.get(key_idx) if blocks is not None else None
            if prefixes is None:
                prefixes = _block_prefixes(parent)
                if blocks is not None:
                    blocks[key_idx] = prefixes
            span = node.range()
            prior_parts, prior_members = prefixes[span.start.index, span.end.index]
            parts.extend(prior_parts)
            members.update(prior_members)
        elif kind in _OPAQUE_KINDS:
            parts.append("?")
        node = parent
    result = " && ".join(reversed(parts))
    return result if len(result) <= 240 else "?"


def scoped(node: SgNode, name: str, scopes: dict[str, dict[int, str]]) -> str:
    if name in scopes:
        for parent in node.ancestors():
            if (key_idx := parent.range().start.index) in scopes[name]:
                return scopes[name][key_idx]
    return name


def _setting(node: SgNode, name: str, guard: str) -> Effect:
    args = arguments(node)
    value = ""
    parent = node.parent()
    if name in WRITE:
        value = expression(args[1] if len(args) > 1 else None)
    elif parent and parent.kind() == "variable_declarator" and (decl := parent.field("name")):
        value = identifier(decl.text())
    area = name.rpartition(".")[0].removeprefix("window.") if name in STORAGE_READ | STORAGE_WRITE else ""
    action = "writes" if name in WRITE else "reads"
    return Effect(node.range().start.line + 1, action, key(node), value, guard, storage=area)


def called(
    node: SgNode,
    item: Symbol,
    imports: dict[str, str],
    local: set[str],
    when: str | Callable[[], str],
    scopes: dict[str, dict[int, str]],
    bases: dict[str, str],
) -> Effect | None:
    fn = node.field("function")
    name = scoped(node, fn.text(), scopes) if fn else ""
    line = node.range().start.line + 1
    if name in READ | WRITE:
        return _setting(node, name, when() if callable(when) else when)
    if name == "fetch" or name.startswith("axios."):
        args = arguments(node)
        path = ""
        if args and args[0].kind() in {"string", "template_string"}:
            path = re.split("[?#]", args[0].text()[1:-1], maxsplit=1)[0]
            if (
                args[0].kind() == "template_string"
                and (prefix := re.fullmatch(r"\$\{(\w+\.\w+)\}(/.+)", path))
                and prefix[1] in bases
                and scoped(node, prefix[1].split(".")[0], scopes)
            ):
                path = bases[prefix[1]] + prefix[2]
                item.issues.append("Request path inferred from store field, base URL unverified")
        verb = "GET" if len(args) == 1 else "?"
        if name.startswith("axios."):
            verb = name[6:].upper()
        elif len(args) > 1 and args[1].kind() == "object":
            methods = [
                c
                for c in args[1].children()
                if c.kind() == "pair" and (k := c.field("key")) and k.text().strip("'\"") == "method"
            ]
            if len(methods) == 1 and (method := methods[0].field("value")) and method.kind() == "string":
                verb = method.text()[1:-1].upper()
            if any(c.kind() == "spread_element" for c in args[1].children()):
                verb = "?"
        if verb not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            verb = "?"
        if not re.fullmatch(r"/[A-Za-z][\w./-]{0,96}", path) or PRIVATE.search(path):
            path = "?"
        item.refs.append(("api", path))
        guard = when() if callable(when) else when
        return Effect(line, "requests", path, verb, guard)
    base, dot, member = name.partition(".")
    imported = imports.get(base, "")
    if package_import(imported):
        return None
    if name in local or imported:
        args = arguments(node)
        ref = "member#" + identifier(member) if dot else imports.get(name, name)
        item.refs.append(("call", ref))
        values = ", ".join(expression(a) for a in args[:6])
        guard = when() if callable(when) else when
        # Retain the actual arguments and guard on each individual call site.
        return Effect(line, "calls", identifier(ref.rpartition("#")[-1]), values, guard)
    if _SETTER.fullmatch(name) and name not in {"setTimeout", "setInterval", "setImmediate"}:
        args = arguments(node)
        guard = when() if callable(when) else when
        return Effect(line, "sets", identifier(name), expression(args[0] if args else None), guard)
    return None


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
            key_node, value = child.field("key"), child.field("value")
        elif child.kind() == "jsx_attribute":
            key_node, value = child.children()[0], child.children()[-1]
        else:
            continue
        if key_node and value:
            result[key_node.text().strip("'\"")] = unwrap(value)
    return result


def render_binding(node: SgNode, tag: str, in_jsx_expr: bool) -> str:
    if "{" not in node.text():
        return identifier(tag.partition(".")[0]) if in_jsx_expr else ""
    return " ".join(
        identifier(n.text())
        for n in node.find_all(kind="identifier")
        if in_jsx_expr or n.inside(kind="jsx_expression")
    )[:256]


def _returns_field(block: SgNode, name: str) -> bool:
    return any(
        prop.kind() == "shorthand_property_identifier" and prop.text() == name
        for statement in block.children()
        if statement.kind() == "return_statement"
        for result in statement.children()
        if result.kind() == "object"
        for prop in result.children()
    )


def _constant(node: SgNode, statement: SgNode) -> bool:
    return node.kind() == "variable_declarator" and statement.children()[0].kind() == "const"


class RouteInputs:
    def __init__(self) -> None:
        self.calls: dict[tuple[SgNode, str], tuple[Effect, str]] = {}

    def remember(self, owner: Symbol, node: SgNode, fact: Effect) -> None:
        if owner.kind != "component" or fact.action != "calls" or fact.binding == "?":
            return
        parents = node.ancestors()
        if len(parents) < 3 or not _constant(parents[0], parents[1]):
            return
        block = parents[2]
        self.calls[block, fact.binding] = fact, ""
        if len(parents) < 9 or not _constant(parents[6], parents[7]):
            return
        arrow, _, call, declaration, _, outer = parents[3:9]
        hook, state = call.field("function"), declaration.field("name")
        if arrow.kind() != "arrow_function" or not hook or hook.text() != "useState":
            return
        if not state or state.kind() != "array_pattern":
            return
        first = state.children()[1]
        if first.kind() == "identifier" and _returns_field(block, fact.binding):
            self.calls[outer, f"{first.text()}.{fact.binding}"] = fact, ""

    def render(self, node: SgNode, path: str) -> None:
        child = properties(node).get("element")
        if not child or child.kind() not in {"jsx_self_closing_element", "jsx_element"}:
            return
        if child.kind() == "jsx_element":
            child = child.children()[0]
        block = next((n for n in node.ancestors() if n.kind() == "statement_block"), None)
        if not block:
            return
        for prop in properties(child).values():
            key = block, prop.text()
            if prop.kind() in {"identifier", "member_expression"} and key in self.calls:
                fact, first = self.calls[key]
                if not first:
                    self.calls[key] = fact, path
                elif not fact.shared_input and first != path:
                    fact.shared_input = True


def destinations(node: SgNode, condition: str = "") -> Iterator[tuple[str, str]]:
    node = unwrap(node)
    if node.kind() == "ternary_expression":
        test = expression(node.field("condition"))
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


def forwarding_route(fn: SgNode) -> tuple[str, str] | None:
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
                and not PRIVATE.search(target.text())
            ):
                redirect = target.text()[1:-1]
    return conditions(targets[0], render, set()), redirect


def route_info(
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
    when = conditions(node, scope, set())
    note = ""
    if wrapper:
        when = " && ".join(filter(None, (when, wrapper[0])))
        note = "wrapped component, permission unverified"
        if wrapper[1]:
            note += ", possible redirect " + wrapper[1]
    branches = list(destinations(component, when))
    return ("/" + path.text()[1:-1].lstrip("/"), branches, note) if branches else None
