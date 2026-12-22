"""Read navigation addresses from Playwright source and tell literal addresses from computed ones."""

import re

from ast_grep_py import SgNode

from dokimos.codemap import ts

type Methods = dict[str, tuple[str, dict[str, str]]]
type Constants = dict[tuple[SgNode | None, str], SgNode | None]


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
    )
    return next((a for a in node.ancestors() if a.kind() in boundaries), None)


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


def constant(ident: SgNode, constants: Constants) -> SgNode | None:
    name = ident.text()
    for block in [*ident.ancestors(), None]:
        params = block and (block.field("parameters") or block.field("parameter"))
        if params and name in re.findall(r"[\w$]+", params.text()):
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
        if node.kind() in ("as_expression", "satisfies_expression", "parenthesized_expression"):
            node = node.child(int(node.kind() == "parenthesized_expression"))
        elif node.kind() == "identifier":
            node = constant(node, constants)
        if not node:
            return True
    text = node.text()
    literal = node.kind() == "string" or node.kind() == "template_string" and "${" not in text
    return not literal and not destination(text)


def methods(root: SgNode, module: ts.Module) -> Methods:
    """Map each exported class to its name and method addresses. An empty address is computed at run time."""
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
    return {
        alias: (name, local[name])
        for alias, (src, name) in module.exports.items()
        if not src and name in local
    }
