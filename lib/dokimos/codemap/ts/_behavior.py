"""Internal local-effect and route extraction helpers for the JS/TS analyzer."""

import re
from collections.abc import Iterator

from ast_grep_py import SgNode

from dokimos.core.models import Effect, Symbol, package_import
from dokimos.core.sanitize import PRIVATE

IDENT = r"[A-Za-z_][\w.]{0,79}"
READ = {"useFeatureFlag", "useFlag", "readSetting", "getSetting", "settings.get", "hasPermission"}
WRITE = {"writeSetting", "setSetting", "settings.set"}
OPS = {"&&", "||", "??", "==", "===", "!=", "!==", ">", "<", "<=", ">="}


def identifier(text: str) -> str:
    return text if re.fullmatch(IDENT, text) and not PRIVATE.search(text) else "?"


def arguments(node: SgNode) -> list[SgNode]:
    args = node.field("arguments")
    return [child for child in args.children() if child.is_named()] if args else []


def key(node: SgNode) -> str:
    args = arguments(node)
    if args and args[0].kind() == "string":
        return identifier(args[0].text()[1:-1])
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
            and re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+", text, re.ASCII)
            and not re.search(r"\d{6,}|[0-9a-fA-F]{16,}", text)
        ):
            members.add(text)
        return text
    if kind == "number" and re.fullmatch(r"\d{1,4}", node.text()):
        return node.text()
    if kind == "call_expression" and (fn := node.field("function")) and fn.text() in READ:
        return f"{fn.text()}({key(node)})"
    if kind == "parenthesized_expression" and len(node.children()) == 3:
        return expression(node.children()[1], depth + 1, members)
    if kind == "binary_expression" and (op := node.field("operator")) and op.text() in OPS:
        left = expression(node.field("left"), depth + 1, members)
        right = expression(node.field("right"), depth + 1, members)
        return f"({left} {op.text()} {right})" if len(left) + len(right) < 160 else "?"
    if kind == "unary_expression" and (arg := node.field("argument")):
        operator = node.children()[0].text()
        if operator == "!":
            return "!" + expression(arg, depth + 1, members)
        if operator == "-" and arg.kind() == "number" and re.fullmatch(r"\d{1,4}", arg.text()):
            return "-" + arg.text()
    return "?"


def direct_exit(node: SgNode) -> bool:
    # A callback's exit cannot stop the enclosing render.
    todo = [node]
    for child in todo:
        if child.kind() in {"return_statement", "throw_statement"}:
            return True
        if child.kind() not in {
            "arrow_function",
            "function_expression",
            "function_declaration",
            "method_definition",
            "generator_function",
            "generator_function_declaration",
            "class_declaration",
        }:
            todo.extend(n for n in child.children() if n.is_named())
    return False


def conditions(node: SgNode, owner: SgNode | None, members: set[str]) -> str:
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
            for sibling in parent.children():
                if sibling == node:
                    break
                if sibling.kind() != "if_statement":
                    if direct_exit(sibling):
                        parts.append("?")
                    continue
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
                        parts.append("?")
                    exits.append(exiting)
                if any(exits):
                    cond = expression(sibling.field("condition"), members=members)
                    parts.append("?" if all(exits) else f"!({cond})" if exits[0] else cond)
        elif kind in {
            "switch_case",
            "switch_default",
            "for_statement",
            "for_in_statement",
            "do_statement",
            "while_statement",
            "catch_clause",
        }:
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


def called(
    node: SgNode,
    item: Symbol,
    imports: dict[str, str],
    local: set[str],
    when: str,
    scopes: dict[str, dict[int, str]],
    bases: dict[str, str],
) -> Effect | None:
    fn = node.field("function")
    name = scoped(node, fn.text(), scopes) if fn else ""
    args = arguments(node)
    line = node.range().start.line + 1
    if name in READ | WRITE:
        value = ""
        parent = node.parent()
        if name in WRITE:
            value = expression(args[1] if len(args) > 1 else None)
        elif parent and parent.kind() == "variable_declarator" and (decl := parent.field("name")):
            value = identifier(decl.text())
        return Effect(line, "writes" if name in WRITE else "reads", key(node), value, when)
    if name == "fetch" or name.startswith("axios."):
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
        return Effect(line, "requests", path, verb, when)
    base, dot, member = name.partition(".")
    imported = imports.get(base, "")
    if package_import(imported):
        return None
    if name in local or imported:
        ref = "member#" + identifier(member) if dot else imports.get(name, name)
        item.refs.append(("call", ref))
        values = ", ".join(expression(a) for a in args[:6])
        # Retain the actual arguments and guard on each individual call site.
        return Effect(line, "calls", identifier(ref.rpartition("#")[-1]), values, when)
    if re.fullmatch(r"set[A-Z]\w*", name) and name not in {"setTimeout", "setInterval", "setImmediate"}:
        return Effect(line, "sets", identifier(name), expression(args[0] if args else None), when)
    return None


def summarize(
    root: SgNode,
    owners: dict[int, Symbol],
    imports: dict[str, str],
    scopes: dict[str, dict[int, str]],
    bases: dict[str, str],
) -> None:
    local = {owner.name for owner in owners.values()}
    kinds = (
        "jsx_opening_element",
        "jsx_self_closing_element",
        "jsx_attribute",
        "call_expression",
        "jsx_expression",
        "return_statement",
        "variable_declarator",
        "assignment_expression",
        "throw_statement",
    )
    for node in root.find_all(any=[{"kind": k} for k in kinds]):
        scope = next((a for a in node.ancestors() if a.range().start.index in owners), None)
        if not scope:
            continue
        item = owners[scope.range().start.index]
        line = node.range().start.line + 1
        kind = node.kind()
        fact = None
        members: set[str] = set()
        if kind == "call_expression":
            fact = called(node, item, imports, local, conditions(node, scope, members), scopes, bases)
            if fact and fact.action in {"calls", "requests"}:
                for parent in node.ancestors():
                    if parent == scope:
                        break
                    if parent.kind() == "variable_declarator" and (declaration := parent.field("name")):
                        fact.binding = identifier(declaration.text())
                        break
                    if parent.kind() in {"jsx_opening_element", "jsx_self_closing_element"} and (
                        tag := parent.field("name")
                    ):
                        fact.binding = identifier(imports.get(tag.text(), tag.text()).rpartition("#")[-1])
                        break
        elif kind.startswith("jsx_") and (tag := node.field("name")) and tag.text()[:1].isupper():
            if package_import(imports.get(tag.text(), "")):
                continue
            fact = Effect(
                line,
                "renders",
                identifier(imports.get(tag.text(), tag.text()).rpartition("#")[-1]),
                when=conditions(node, scope, members),
                binding=" ".join(
                    identifier(n.text())
                    for n in node.find_all(kind="identifier")
                    if n.inside(kind="jsx_expression")
                )[:256],
            )
        elif kind == "jsx_attribute" and re.match(r"on[A-Z]\w*=", node.text()):
            name = node.children()[0].text()
            val = node.children()[-1]
            handler = (
                val.children()[1] if val.kind() == "jsx_expression" and len(val.children()) == 3 else None
            )
            target = expression(handler)
            if handler and handler.kind() == "arrow_function" and (body := handler.field("body")):
                fn = body.field("function")
                if fn:
                    target = identifier(fn.text())
            target = scoped(node, target, scopes)
            if target in local or target in imports and not package_import(imports[target]):
                item.refs.append(("event", imports.get(target, target)))
                target = identifier(imports.get(target, target).rpartition("#")[-1])
            element = node.parent()
            tag = element.field("name") if element else None
            control = identifier(tag.text()) if tag else "?"
            fact = Effect(
                line, "event", control + "." + identifier(name), target, conditions(node, scope, members)
            )
        elif kind == "jsx_expression" and (par := node.parent()) and par.kind() == "jsx_element":
            if len(node.children()) == 3 and node.children()[1].kind() in {"identifier", "member_expression"}:
                fact = Effect(
                    line, "displays", expression(node.children()[1]), when=conditions(node, scope, members)
                )
        elif kind == "return_statement" and len(node.children()) > 1:
            result = expression(node.children()[1])
            if result != "?":
                fact = Effect(line, "returns", result, when=conditions(node, scope, members))
        elif kind == "throw_statement":
            fact = Effect(line, "throws", "error", when=conditions(node, scope, members))
        elif kind in {"variable_declarator", "assignment_expression"}:
            field = node.field("name") or node.field("left")
            value = node.field("value") or node.field("right")
            if (
                field
                and value
                and value.kind() in {"binary_expression", "unary_expression", "member_expression"}
            ):
                fact = Effect(
                    line,
                    "binds",
                    identifier(field.text()),
                    expression(value),
                    conditions(node, scope, members),
                )
        if fact:
            if members and fact.when and "?" not in fact.when.replace("??", ""):
                fact.guards = tuple(sorted(members))
            item.effects.append(fact)
        if kind == "call_expression" and fact and fact.action == "sets":
            for parent in node.ancestors():
                if parent == scope:
                    break
                if parent.kind() == "jsx_attribute":
                    event = parent.children()[0].text()
                    if re.fullmatch(r"on[A-Z]\w*", event):
                        item.effects.append(
                            Effect(line, "transition", event, f"{fact.subject}({fact.value})", fact.when)
                        )
                    break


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
