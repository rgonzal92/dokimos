"""Read navigation addresses from Playwright source and tell readable addresses from the rest."""

import re

from ast_grep_py import SgNode

from dokimos.codemap import ts
from dokimos.store.codemap_store import LINK_LABEL

type Methods = dict[str, tuple[str, dict[str, str]]]
type Constants = dict[tuple[SgNode | None, str], SgNode | None]
type Bindings = dict[tuple[SgNode | None, str], list[SgNode | None]]

ARGUMENT = "argument:"
_DECLARED = (
    "variable_declarator",
    "function_declaration",
    "class_declaration",
    "for_in_statement",
    "assignment_expression",
    "augmented_assignment_expression",
)


def _optional_chain(node: SgNode | None) -> bool:
    """Follow only the receiver of a call or subscript. Parentheses end an optional chain."""
    while node and node.kind() in (
        "call_expression",
        "member_expression",
        "subscript_expression",
        "non_null_expression",
    ):
        if any(child.kind() in ("optional_chain", "?.") for child in node.children()):
            return True
        node = node.child(0)
    return False


def scope(node: SgNode) -> SgNode | None:
    boundaries = (
        "statement_block",
        "arrow_function",
        "if_statement",
        "ternary_expression",
        "binary_expression",
        "for_statement",
        "for_in_statement",
        "while_statement",
        "switch_case",
        "switch_default",
    )
    if node.kind() == "call_expression" and _optional_chain(node):
        return node
    for parent in node.ancestors():
        if parent.kind() in boundaries:
            return parent
        if (
            parent.kind() in ("assignment_pattern", "object_assignment_pattern")
            and parent.field("right") == node
        ):
            return parent
        if (
            parent.kind() == "augmented_assignment_expression"
            and parent.field("right") == node
            and (operator := parent.field("operator"))
            and operator.text() in ("||=", "&&=", "??=")
        ):
            return parent
        if (node.kind() == "arguments" or parent.field("index") == node) and _optional_chain(parent):
            return parent
        node = parent
    return None


def nodes(call: SgNode) -> list[SgNode]:
    args = call.field("arguments")
    return [n for n in args.children() if n.is_named() and n.kind() != "comment"] if args else []


def args(call: SgNode) -> list[str]:
    return [n.text() for n in nodes(call)]


def quoted(text: str) -> str:
    match = re.fullmatch(r"""(['"\x60])((?:(?!\1)[^\\\n])+)\1""", text)
    return text[1:-1] if match and "${" not in text else ""


def destination(text: str) -> str:
    ident = r"[A-Za-z_$][\w$]*"
    match = re.fullmatch(rf"`\$\{{{ident}(?:\.{ident})*\}}(/(?!/)[^$`\\\s]*)`", text)
    return match[1] if match else quoted(text)


def declared(root: SgNode) -> Constants:
    constants: Constants = {}
    for decl in root.find_all(any=[{"kind": "variable_declarator"}, {"kind": "assignment_expression"}]):
        if ident := decl.field("name") or decl.field("left"):
            key = scope(decl), ident.text()
            parent = decl.parent()
            constants[key] = (
                decl if key not in constants and parent and parent.text().startswith("const ") else None
            )
    return constants


def _names(node: SgNode) -> list[str]:
    return re.findall(r"[\w$]+", node.text())


def _parameter(block: SgNode, name: str) -> bool:
    params = block.field("parameters") or block.field("parameter")
    return params is not None and name in _names(params)


def _held(name: str, node: SgNode, found: Bindings) -> list[SgNode | None] | None:
    """List the values a name can hold at a node. The result is None when no local code declares it."""
    for block in [*node.ancestors(), None]:
        if block and _parameter(block, name):
            return [None]
        if (block, name) in found:
            return found[block, name]
    return None


def bindings(root: SgNode) -> Bindings:
    """Map each name to the values it can hold in its scope. None marks a value that cannot be read."""
    found: Bindings = {}
    writes: list[tuple[str, SgNode, list[SgNode | None]]] = []
    for node in root.find_all(any=[{"kind": kind} for kind in _DECLARED]):
        target = node.field("name") or node.field("left")
        if not target or target.kind() == "member_expression":
            continue
        loop = node.kind() == "for_in_statement"
        value = node.field("value") or node.field("right")
        values = [value if target.kind() == "identifier" and not loop else None]
        if node.kind() == "variable_declarator" and not value:
            values = []
        parent = node.parent()
        hoisted = parent and parent.kind() == "variable_declaration"
        blocks = [*node.ancestors(), None] if hoisted else [node if loop else scope(node)]
        for name in _names(target):
            if node.field("left") and not node.field("kind"):
                writes.append((name, node, values))
            else:
                for block in blocks:
                    found.setdefault((block, name), []).extend([None] if hoisted else values)
    for name, node, values in writes:
        if (held := _held(name, node, found)) is not None:
            held.extend(values)
    return found


def _bare(node: SgNode | None) -> SgNode | None:
    while node and node.kind() in (
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
        "parenthesized_expression",
    ):
        node = node.child(int(node.kind() == "parenthesized_expression"))
    return node


def _created(node: SgNode | None, found: Bindings) -> str:
    node = _bare(node)
    maker = node and (node.field("constructor") or node.field("function"))
    if not maker or maker.kind() != "identifier" or _held(maker.text(), maker, found) is not None:
        return ""
    return maker.text()


def page_class(receiver: SgNode | None, found: Bindings) -> str:
    """Name the import that made a page object. The name is empty when there is none or more than one."""
    node = _bare(receiver)
    if not node or node.kind() != "identifier":
        return _created(node, found)
    values = _held(node.text(), node, found)
    if values is None:
        return node.text()
    names = {_created(value, found) for value in values}
    return names.pop() if len(names) == 1 else ""


def nested(node: SgNode, block: SgNode, found: Bindings) -> str:
    """Read an address held in a constant that is declared deeper than the test's own block."""
    values = _held(node.text(), node, found) if node.kind() == "identifier" else None
    if not values or len(values) != 1 or not (value := values[0]):
        return ""
    decl = value.parent()
    line = decl.parent() if decl else None
    if not line or not line.text().startswith("const ") or scope(value) == block:
        return ""
    bare = _bare(value)
    return destination(bare.text()) if bare and block in value.ancestors() else ""


def constant(ident: SgNode, constants: Constants) -> SgNode | None:
    name = ident.text()
    for block in [*ident.ancestors(), None]:
        if block and _parameter(block, name):
            return None
        if (block, name) in constants:
            decl = constants[block, name]
            return decl.field("value") if decl else None
    return None


def computed(call: SgNode, constants: Constants) -> bool:
    node = next(iter(nodes(call)), None)
    if not node:
        return False
    for _ in range(8):
        node = _bare(node)
        if node and node.kind() != "identifier":
            break
        if not node or not (node := constant(node, constants)):
            return True
    text = node.text()
    literal = node.kind() == "string" or node.kind() == "template_string" and "${" not in text
    return not literal and not destination(text)


def role_name(call: SgNode) -> SgNode | None:
    """The accessible name a `getByRole` call asks for, unless its options can match other names."""
    options = nodes(call)[1:]
    if len(options) != 1 or options[0].kind() != "object":
        return None
    if re.search(r"\bexact\s*:\s*false|\.\.\.", options[0].text()):
        return None
    for item in options[0].children():
        if item.kind() == "shorthand_property_identifier" and item.text() == "name":
            return item
        if re.match(r"name\s*:", item.text()):
            return item.field("value")
    return None


def _clicked_link(call: SgNode, constants: Constants) -> SgNode | None:
    fn = call.field("function")
    target, action = (fn.field("object"), fn.field("property")) if fn else (None, None)
    if not target or not action or action.text() != "click":
        return None
    if target.kind() == "identifier":
        target = constant(target, constants)
    maker = target.field("function") if target else None
    if not target or not maker or not maker.text().endswith(".getByRole"):
        return None
    return role_name(target) if quoted(args(target)[0]) == "link" else None


def _link_label(method: SgNode, constants: Constants) -> str:
    """Name the one link a method always clicks, or the argument that names it."""
    body, params = method.field("body"), method.field("parameters")
    clicks = [
        (call, name)
        for call in method.find_all(kind="call_expression")
        if (name := _clicked_link(call, constants))
    ]
    if len(clicks) != 1 or not body or not params or scope(clicks[0][0]) != body:
        return ""
    name = clicks[0][1]
    if text := quoted(name.text()):
        return LINK_LABEL + text
    changed = any(ident == name.text() and at and method in at.ancestors() for at, ident in constants)
    patterns = [p.field("pattern") for p in params.children() if p.is_named() and p.kind() != "comment"]
    names = [pattern.text() if pattern else "" for pattern in patterns]
    return ARGUMENT + str(names.index(name.text())) if name.text() in names and not changed else ""


def methods(root: SgNode, module: ts.Module) -> Methods:
    """Map each exported class to its name and method addresses. An empty address could not be read.

    A method that clicks a link has `LINK_LABEL` and its label, or `ARGUMENT` and the position of the label.
    """
    local: dict[str, dict[str, str]] = {}
    constants = declared(root)
    for method in root.find_all(kind="method_definition"):
        name = method.field("name")
        owner = next(
            (
                a
                for a in method.ancestors()
                if a.kind() in ("class_declaration", "function_declaration", "variable_declarator")
            ),
            None,
        )
        if not name or not owner or not (key := owner.field("name")):
            continue
        calls = [
            c
            for c in method.find_all(kind="call_expression")
            if (fn := c.field("function")) and fn.text() in ("page.goto", "this.page.goto")
        ]
        direct = len(calls) == 1 and scope(calls[0]) == method.field("body")
        url = destination((args(calls[0]) or [""])[0]) if direct else ""
        if url or calls and all(computed(c, constants) for c in calls):
            local.setdefault(key.text(), {})[name.text()] = url
        elif not calls and (label := _link_label(method, constants)):
            local.setdefault(key.text(), {})[name.text()] = label
    return {
        alias: (name, local[name])
        for alias, (src, name) in module.exports.items()
        if not src and name in local
    }
