"""Local bindings between a producer, JSX attributes and component uses."""

from collections import Counter

from ast_grep_py import SgNode

from dokimos.codemap.ts._behavior import ROUTE_KEYS, destinations, expression, identifier, properties, unwrap
from dokimos.codemap.ts._modules import names
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import Effect, Input, Symbol


def _writes(body: SgNode) -> Counter[str]:
    changes: Counter[str] = Counter()
    kinds = {
        "variable_declarator": "name",
        "function_declaration": "name",
        "arrow_function": "parameter",
        "catch_clause": "parameter",
        "required_parameter": "pattern",
        "optional_parameter": "pattern",
        "assignment_expression": "left",
        "augmented_assignment_expression": "left",
        "update_expression": "argument",
    }
    for node in body.find_all(any=[{"kind": k} for k in kinds]):
        if target := node.field(kinds[node.kind()]):
            if target.kind() == "member_expression":
                changes[target.text()] += 1
            else:
                changes.update(names(target))
    return changes


def parameters(item: Symbol, fn: SgNode, imports: dict[str, str]) -> None:
    if params := fn.field("parameters"):
        args = [p.field("pattern") or p for p in params.children() if p.is_named()]
    else:
        args = [param] if (param := fn.field("parameter")) else []
    item.parameters = tuple(identifier(arg.text()) for arg in args)
    body = fn.field("body")
    if item.kind == "function" and len(args) == 2 and body and len(body.children()) == 3:
        check = body.find(pattern="return $LIST.includes($ROUTE)")
        if not check:
            check = body.find(pattern="return $LIST.some($P=>$M($P,$ROUTE))")
            if check and imports.get(check["M"].text()) != "react-router-dom#matchPath":
                return
        item.route_matcher = bool(check and (check["LIST"].text(), check["ROUTE"].text()) == item.parameters)
    if item.kind == "function" and len(args) == 4 and body and args[1].kind() == "object_pattern":
        frame = body.find(pattern="return $CREATE($TAG,{$$$,src:$O,$$$,...$P})")
        item.frame_factory = bool(
            frame
            and frame["TAG"].text()[1:-1] == "iframe"
            and imports.get(frame["CREATE"].text()) == "react#createElement"
            and frame["O"].text() == "origin"
            and "origin" in names(args[1])
            and frame["P"].text() == item.parameters[3]
        )
    if item.kind != "component" or not args or not body:
        return
    bindings = _bindings(body, args[0])
    if bindings:
        _uses(item, body, imports, bindings)


def _bindings(body: SgNode, arg: SgNode) -> dict[str, str]:
    bindings = {}
    for key in arg.children():
        if key.kind() in {"pair_pattern", "shorthand_property_identifier_pattern"}:
            bindings[(key.field("value") or key).text()] = (key.field("key") or key).text()
    if arg.kind() == "identifier":
        for member in body.find_all(kind="member_expression"):
            base, _, prop = member.text().partition(".")
            if base == arg.text() and prop.isidentifier():
                bindings[member.text()] = prop
    if not bindings:
        return {}
    writes = _writes(body)
    bindings = {k: v for k, v in bindings.items() if not writes[k] and not writes[k.partition(".")[0]]}
    for decl in body.find_all(kind="variable_declarator"):
        lhs, rhs, statement = decl.field("name"), decl.field("value"), decl.parent()
        if lhs and rhs and statement and statement.parent() == body and _constant(decl, statement):
            if writes[lhs.text()] == 1 and rhs.text() in bindings:
                bindings[lhs.text()] = bindings[rhs.text()]
    return bindings


def _overridden(child: SgNode, prop: str) -> bool:
    keys = [c.children()[0].text() for c in child.children() if c.kind() == "jsx_attribute"]
    return keys.count(prop) != 1 or any(c.kind() == "jsx_expression" for c in child.children())


def _layout(opening: SgNode) -> str:
    props = properties(opening)
    if "path" in props:
        return ""
    keys = [key for key in ROUTE_KEYS if key in props]
    if not keys:
        return "?" if any(c.kind() == "jsx_expression" for c in opening.children()) else ""
    if len(keys) != 1 or _overridden(opening, keys[0]):
        return "?"
    element = props[keys[0]]
    if keys[0] == "element":
        if element.kind() not in {"jsx_element", "jsx_self_closing_element"}:
            return "?"
    elif element.kind() != "identifier":
        return "?"
    return next((name for name, _ in destinations(element)), "?")


def _uses(item: Symbol, body: SgNode, imports: dict[str, str], bindings: dict[str, str]) -> None:
    for expr in body.find_all(kind="jsx_expression"):
        local = unwrap(expr).text()
        if local not in bindings or not (parent := expr.parent()):
            continue
        field, line = bindings[local], expr.range().start.line + 1
        if parent.kind() == "jsx_element":
            item.inputs.append(Input(field, "displays " + local, line))
        elif parent.kind() == "jsx_attribute" and (child := parent.parent()) and (tag := child.field("name")):
            if _overridden(child, parent.children()[0].text()):
                continue
            target = imports.get(tag.text(), tag.text())
            item.inputs.append(Input(field, local, line, target, parent.children()[0].text()))

    for call in body.find_all(kind="call_expression"):
        if not (fn_name := call.field("function")) or fn_name.kind() != "identifier":
            continue
        args = arguments(call)
        for arg in args[:6]:
            if (local := arg.text()) in bindings:
                values = ", ".join(expression(a) for a in args[:6])
                detail = f"{identifier(fn_name.text())}({values})"
                item.inputs.append(Input(bindings[local], detail, arg.range().start.line + 1))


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
    def __init__(self, imports: dict[str, str]) -> None:
        self.imports = imports
        self.mutable: set[tuple[SgNode, str]] = set()
        self.writes: dict[SgNode, Counter[str]] = {}
        self.calls: dict[tuple[SgNode, str], tuple[Effect, str, str, str]] = {}

    def remember(self, owner: Symbol, node: SgNode, fact: Effect) -> None:
        if owner.kind != "component" or fact.action != "calls" or fact.binding == "?":
            return
        parents = node.ancestors()
        if len(parents) < 3 or parents[0].kind() != "variable_declarator":
            return
        block = parents[2]
        if not (fn := node.field("function")) or fn.kind() != "identifier":
            return
        ref = self.imports.get(fn.text(), fn.text())
        self.calls[block, fact.binding] = fact, ref, fn.text(), ""
        if not _constant(parents[0], parents[1]):
            self.mutable.add((block, fact.binding))
            return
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
            self.calls[outer, f"{first.text()}.{fact.binding}"] = fact, ref, fn.text(), ""

    def render(self, node: SgNode, route: Symbol, owner: Symbol) -> None:
        block = next((n for n in node.ancestors() if n.kind() == "statement_block"), None)
        self._layouts(node, route)
        if block and (element := properties(node).get("element")):
            if element.kind() == "ternary_expression":
                for field in ("consequence", "alternative"):
                    if branch := element.field(field):
                        self._child(unwrap(branch), route, owner, block)
            else:
                self._child(element, route, owner, block)

    def _changes(self, block: SgNode) -> Counter[str]:
        if block not in self.writes:
            self.writes[block] = _writes(block.parent() or block)
        return self.writes[block]

    def _layouts(self, node: SgNode, route: Symbol) -> None:
        """Bind enclosing JSX layouts independently of the child's URL and rendered component."""
        if node.kind() == "jsx_opening_element":
            node = node.parent() or node
        depth = 0
        uncertain = False
        for parent in node.ancestors():
            if parent.kind() != "jsx_element":
                if parent.kind() == "binary_expression":
                    operator = parent.field("operator")
                    uncertain |= not operator or operator.text() != "&&" or parent.field("right") != node
                elif parent.kind() not in {
                    "jsx_expression",
                    "parenthesized_expression",
                    "ternary_expression",
                }:
                    uncertain = True
                node = parent
                continue
            node = parent
            opening = parent.children()[0]
            tag = opening.field("name")
            if tag and tag.text() != "Route":
                return
            if depth == 6:
                route.issues.append("limit: route parents nested past 6")
                return
            depth += 1
            if not tag:
                continue
            if name := _layout(opening):
                scopes = {"statement_block", "arrow_function"}
                shadowed = any(self._changes(p)[name] for p in node.ancestors() if p.kind() in scopes)
                target = "?" if uncertain or shadowed else self.imports.get(name, name)
                route.refs.append(("layout", target))

    def _child(self, child: SgNode, route: Symbol, owner: Symbol, block: SgNode) -> None:
        if child.kind() == "jsx_element":
            child = child.children()[0]
        if not (tag := child.field("name")) or not tag.text()[:1].isupper():
            return
        target = self.imports.get(tag.text(), tag.text())
        for prop, value in properties(child).items():
            if value.kind() not in {"identifier", "member_expression"}:
                continue
            name = value.text()
            state, _, field = name.rpartition(".")
            key = block, name
            line = value.range().start.line + 1
            item = Input(field, name, line, target, prop, owner.name, state)
            writes = self._changes(block)
            item.uncertain = (
                key in self.mutable
                or writes[state or name] > 1
                or bool(state and writes[name])
                or bool(writes[tag.text()])
                or _overridden(child, prop)
            )
            if key in self.calls:
                fact, ref, caller, first = self.calls[key]
                item.uncertain |= bool(writes[caller])
                if not item.uncertain:
                    if not first:
                        self.calls[key] = fact, ref, caller, route.name
                    elif not fact.shared_input and first != route.name:
                        fact.shared_input = True
                item.producer, item.call_line, item.binding = ref, fact.line, fact.binding
            if item.producer or state:
                route.inputs.append(item)
