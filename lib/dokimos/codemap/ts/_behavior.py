"""Internal local-effect and route extraction helpers for the JS/TS analyzer."""

import re
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from ast_grep_py import SgNode
from blake3 import blake3

from dokimos.codemap.ts import _requests
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import REDIRECTS, WEB_STORAGE, Effect, Symbol, package_import
from dokimos.core.sanitize import LONG_NUM, PRIVATE, literal, private

if TYPE_CHECKING:
    from dokimos.codemap.ts._modules import Bindings

IDENT = re.compile(r"[A-Za-z_][\w.]{0,79}")
_MEMBER = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+", re.ASCII)
_SMALL_NUM = re.compile(r"\d{1,4}")
_SETTER = re.compile(r"set[A-Z]\w*")
_STOP_KINDS = frozenset(
    "arrow_function function_expression function_declaration method_definition "
    "generator_function generator_function_declaration class_declaration".split()
)
_FORKS = frozenset("if_statement ternary_expression switch_statement try_statement".split())
_REFUSAL = re.compile(
    r"(?:\w+\.)*(?:redirect|permanentRedirect|notFound|forbidden|unauthorized)\("
    r"|(?:\w+\.)*(?:writeHead|status|sendStatus|sendError)\(\s*[45]\d\d\b"
    r"|(?:new (?:Next)?Response|(?:Next)?Response\.json)\(.*\bstatus:\s*[45]\d\d\b",
    re.S,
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
ROUTE_KEYS = ("component", "Component", "element")


def identifier(text: str) -> str:
    return text if IDENT.fullmatch(text) and not PRIVATE.search(text) else "?"


def key(node: SgNode) -> str:
    args = arguments(node)
    if args and args[0].kind() in {"string", "template_string"}:
        name = args[0].text()[1:-1]
        if re.fullmatch(r"[\w.-]{1,80}", name) and not private(name):
            return name
    return "?"


def limited(issues: list[str] | None, reason: str) -> str:
    label = "limit: " + reason
    if issues is not None and label not in issues:
        issues.append(label)
    return "?"


def sealed(before: str, *nodes: SgNode) -> str:
    """A digest of the conditions these nodes test, as the source writes them, after an earlier digest."""
    fields = {"binary_expression": "left", "switch_case": "value"}
    tests = (node.field(fields.get(node.kind(), "condition")) for node in nodes)
    texts = [before, *(" ".join(test.text().split()) for test in tests if test)]
    return blake3("\n".join(texts).encode()).hexdigest()[:16]


def route_hidden(node: SgNode, when: str) -> str:
    """The digest behind a route's condition, when that condition shows part of it as `?`."""
    tests = (*node.find_all(kind="ternary_expression"), *node.ancestors())
    return sealed("", *tests) if "?" in when else ""


def _member(text: str) -> bool:
    return len(text) <= 64 and bool(_MEMBER.fullmatch(text)) and not LONG_NUM.search(text)


def expression(
    node: SgNode | None, depth: int = 0, members: set[str] | None = None, issues: list[str] | None = None
) -> str:
    """Only reconstruct known operators, identifiers and small safe scalar literals."""
    if not node or depth >= 12:
        return "?"
    kind = node.kind()
    if kind == "parenthesized_expression" and len(node.children()) == 3:
        return expression(node.children()[1], depth + 1, members, issues)
    if kind == "binary_expression" and (op := node.field("operator")) and op.text() in OPS:
        return _binary(node, op.text(), depth + 1, members, issues)
    if kind == "unary_expression" and (arg := node.field("argument")):
        operator = node.children()[0].text()
        if operator == "!":
            return "!" + expression(arg, depth + 1, members, issues)
        if operator == "-" and arg.kind() == "number" and _SMALL_NUM.fullmatch(arg.text()):
            return "-" + arg.text()
    return _leaf(node, kind, members)


def _leaf(node: SgNode, kind: str, members: set[str] | None) -> str:
    if kind in {"identifier", "member_expression", "true", "false", "null", "undefined"}:
        text = identifier(node.text())
        if members is not None and kind == "member_expression" and _member(text):
            members.add(text)
        return text
    if kind == "number" and _SMALL_NUM.fullmatch(node.text()):
        return node.text()
    if kind == "call_expression" and (fn := node.field("function")) and fn.text() in READ:
        return f"{fn.text()}({key(node)})"
    return "?"


def _binary(node: SgNode, op: str, depth: int, members: set[str] | None, issues: list[str] | None) -> str:
    sides = [node.field("left"), node.field("right")]
    values = [side.text()[1:-1] if side and side.kind() == "string" else None for side in sides]
    texts = [
        "" if value is not None else expression(side, depth, members, issues)
        for side, value in zip(sides, values, strict=True)
    ]
    # A compared value shows only beside a role- or state-like field that shows, so
    # `authToken === "abc"` and `user.name === "alice"` stay hidden.
    if op in _EQUALITY and "?" not in "".join(texts):
        field = "".join(texts)
        texts = [text or literal(value or "", field) for text, value in zip(texts, values, strict=True)]
    left, right = (text or "?" for text in texts)
    return (
        f"({left} {op} {right})"
        if len(left) + len(right) < 160
        else limited(issues, "expression truncated at 160")
    )


def guard_parts(node: SgNode, issues: list[str]) -> tuple[dict[SgNode | None, str], set[str]]:
    binary = node.kind() == "binary_expression"
    operator = node.field("operator")
    op = operator.text() if operator else ""
    if binary and op not in {"&&", "||", "??"}:
        return {}, set()
    cond = node.field("left" if binary else "condition")
    members: set[str] = set()
    text = expression(cond, members=members, issues=issues)
    if cond and len(cond.text()) > 240:
        limited(issues, "condition exceeds 240")
    if binary:
        return {node.field("right"): {"&&": text, "||": f"!({text})", "??": f"nullish({text})"}[op]}, members
    return {node.field("consequence"): text, node.field("alternative"): f"!({text})"}, members


def single_guards(symbols: list[Symbol]) -> list[Symbol]:
    """Keep each guard with no effect once per file. A repeat marks the first one ambiguous."""
    kept: list[Symbol] = []
    sites: dict[str, Symbol] = {}
    for item in symbols:
        if item.kind == "guard_site" and (first := sites.setdefault(item.name, item)) is not item:
            first.ambiguous = True
        else:
            kept.append(item)
    return kept


def refusal(node: SgNode) -> str:
    """Whether an `if` itself answers with a refusal or sends the user elsewhere, as a guard's reason.

    An `if` nested in its branch answers for its own condition, not for this one.
    """
    branch = node.field("consequence") if node.kind() == "if_statement" else None
    waiting = [branch] if branch else []
    while waiting:
        step = waiting.pop()
        kind = step.kind()
        if kind in {"jsx_opening_element", "jsx_self_closing_element"}:
            name = step.field("name")
            if name and name.text() in REDIRECTS:
                return "refuses"
        elif kind in {"call_expression", "new_expression"} and _REFUSAL.match(step.text()):
            return "refuses"
        if kind not in _STOP_KINDS and kind not in _FORKS:
            waiting += step.children()
    return ""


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


def _prior_exits(block: SgNode, target: SgNode) -> list[str]:
    prior: list[str] = []
    for sibling in block.children():
        if sibling == target:
            break
        block_exit_step(sibling, prior, set())
    return prior


def conditions(node: SgNode, owner: SgNode | None) -> str:
    parts: list[str] = []
    for parent in node.ancestors():
        if parent == owner:
            break
        kind = parent.kind()
        if kind in {"ternary_expression", "if_statement"}:
            if node in (parent.field("consequence"), parent.field("alternative")):
                cond = expression(parent.field("condition"))
                parts.append(cond if node == parent.field("consequence") else f"!({cond})")
        elif kind == "binary_expression" and node == parent.field("right"):
            operator = parent.field("operator")
            if operator and operator.text() in {"&&", "||", "??"}:
                left = expression(parent.field("left"))
                parts.append({"&&": left, "||": f"!({left})", "??": f"nullish({left})"}[operator.text()])
        elif kind == "statement_block":
            parts.extend(_prior_exits(parent, node))
        elif kind in _OPAQUE_KINDS:
            parts.append("?")
        node = parent
    result = " && ".join(reversed(parts))
    return result if len(result) <= 240 else "?"


def _setting(node: SgNode, name: str, guard: str) -> Effect | None:
    if name in STORAGE_WRITE and node.inside(pattern="$PAGE.addInitScript($$$)"):
        return None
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
    bindings: "Bindings",
    local: set[str],
    when: Callable[[], str],
    scoped: Callable[[str], str],
) -> Effect | None:
    fn = node.field("function")
    name = scoped(fn.text()) if fn else ""
    line = node.range().start.line + 1
    if name in READ | WRITE:
        return _setting(node, name, when())
    if name == "fetch" or name.startswith("axios."):
        args, inferred = arguments(node), "Request path inferred from store field, base URL unverified"

        def base_path(field: str) -> str:
            found = bindings.bases.get(field, "") if scoped(field.partition(".")[0]) else ""
            if found and inferred not in item.issues:
                item.issues.append(inferred)
            return found

        path = _requests.path(next(iter(args), None), base_path)
        item.refs.append(("api", path))
        return Effect(line, "requests", path, _requests.verb(name, args), when())
    base, dot, member = name.partition(".")
    imported = bindings.imports.get(base, "")
    if package_import(imported):
        return None
    if name in local or imported:
        args = arguments(node)
        ref = "member#" + identifier(member) if dot else bindings.imports.get(name, name)
        item.refs.append(("call", ref))
        values = ", ".join(expression(a, issues=item.issues) for a in args[:6])
        # Retain the actual arguments and guard on each individual call site.
        return Effect(line, "calls", identifier(ref.rpartition("#")[-1]), values, when())
    if _SETTER.fullmatch(name) and name not in {"setTimeout", "setInterval", "setImmediate"}:
        value = expression(next(iter(arguments(node)), None), issues=item.issues)
        return Effect(line, "sets", identifier(name), value, when())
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


def redirect(node: SgNode, name: str) -> str:
    """The fixed route a rendered redirect leads to."""
    to = properties(node).get("to") if name in REDIRECTS else None
    return literal(to.text()[1:-1], "pathname").strip('"?') if to and to.kind() == "string" else ""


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


def _forwarded_render(body: SgNode, rest: str) -> SgNode | None:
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
    if len(spreads) != 1 or re.sub(r"\s+", "", spreads[0].text()) != "{..." + rest + "}" or "path" in props:
        return None
    render = props.get("render")
    return render if render and render.kind() == "arrow_function" else None


def forwarding_route(fn: SgNode) -> tuple[str, str] | None:
    """Recognize only wrappers forwarding both the path and the supplied component."""
    params = fn.field("parameters")
    body = fn.field("body")
    if not params or not body:
        return None
    match = re.fullmatch(r"\(\s*\{\s*component\s*:\s*([A-Z]\w*)\s*,\s*\.\.\.(\w+)\s*}\s*\)", params.text())
    if not match or not (render := _forwarded_render(body, match[2])):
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
    return conditions(targets[0], render), redirect


def _route_path(node: SgNode, path: str, wrappers: dict[str, tuple[str, str]]) -> str:
    for parent in node.ancestors():
        if path.startswith("/") or parent.kind() in _STOP_KINDS:
            break
        if parent.kind() == "pair":
            key = parent.field("key")
            if not key or key.text().strip("'\"") != "children":
                break
            owner = parent.parent()
        elif parent.kind() == "jsx_element":
            owner = parent.children()[0]
            tag = owner.field("name")
            if owner == node or not tag or tag.text() != "Route" and tag.text() not in wrappers:
                continue
        else:
            continue
        if owner and (prefix := properties(owner).get("path")):
            if prefix.kind() != "string":
                return ""
            path = prefix.text()[1:-1].rstrip("/") + "/" + path
    return "/" + path.strip("/")


def route_info(
    node: SgNode, wrappers: dict[str, tuple[str, str]]
) -> tuple[str, list[tuple[str, str]], str] | None:
    tag = node.field("name")
    wrapper = wrappers.get(tag.text()) if tag else None
    if node.kind() != "object" and (not tag or tag.text() != "Route" and not wrapper):
        return None
    props = properties(node)
    path = props.get("path")
    if not path or path.kind() != "string" and node.kind() != "object":
        return None
    component = next((props[key] for key in ROUTE_KEYS if key in props), None)
    if not component:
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
    when = conditions(node, scope)
    note = ""
    if wrapper:
        when = " && ".join(filter(None, (when, wrapper[0])))
        note = "wrapped component, permission unverified"
        if wrapper[1]:
            note += ", possible redirect " + wrapper[1]
    branches = list(destinations(component, when))
    if not branches or all(name in REDIRECTS for name, _ in branches):
        return None
    if path.kind() != "string":
        return "", [], "limit: unresolved route path"
    route = _route_path(node, path.text()[1:-1], wrappers)
    return (route, branches, note) if route else ("", [], "limit: unresolved route parent")
