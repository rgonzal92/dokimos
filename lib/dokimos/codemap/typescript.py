"""Associate JSX, calls and validation rules with the enclosing declaration."""

import re

from ast_grep_py import SgNode

from dokimos.codemap import behavior, graphql
from dokimos.core.models import Symbol

READS = {
    "flag": r"""(?:use(?:Feature)?Flag|isEnabled|hasFeature|isFeatureEnabled)\(['"]([\w.-]+)""",
    "query_param": r"""(?:params|searchParams|query|URLSearchParams\([^)]*\))\.get\(['"]([\w.-]+)""",
    "storage_key": r"""(?:local|session)Storage\.getItem\(['"]([\w.-]+)""",
    "store": r"\buse(\w*Store)\(",
    "api": r"""(?:fetch|axios\.\w+)\(\s*['"\x60]([^'"\x60?#]+)""",
}


def extract(root: SgNode) -> list[Symbol]:
    result: list[Symbol] = []
    owners: dict[int, Symbol] = {}
    imports: dict[str, str] = {}
    for imp in root.find_all(kind="import_statement"):
        source = imp.field("source")
        if not source:
            continue
        module = source.text()[1:-1]
        for spec in imp.find_all(kind="import_specifier"):
            if imported := spec.field("name"):
                local = spec.field("alias") or imported
                imports[local.text()] = module + "#" + imported.text()
        if namespace := re.match(r"import\s+\*\s+as\s+(\w+)", imp.text()):
            imports[namespace[1]] = module + "#" + namespace[1]
        if default := re.match(r"import\s+(\w+)\s*(?:from|,)", imp.text()):
            imports[default[1]] = module + "#" + default[1]
    for decl in root.find_all(
        any=[{"kind": k} for k in ("function_declaration", "class_declaration", "variable_declarator")]
    ):
        if not (ident := decl.field("name")) or ident.kind() not in {"identifier", "type_identifier"}:
            continue
        fn = decl.field("value") or decl
        if fn.kind() not in {
            "function_declaration",
            "function_expression",
            "arrow_function",
        } and not re.fullmatch(r"(?:[A-Z]|use[A-Z]).*|\w+(?:Schema|Store)", ident.text()):
            continue
        name = ident.text()
        kind = "store" if name.endswith("Store") else "component" if name[0].isupper() else "symbol"
        if kind == "symbol" and not name.startswith("use") and not name.endswith("Schema"):
            kind = "function"
        item = Symbol(kind, name, ident.range().start.line + 1)
        if params := fn.field("parameters"):
            item.parameters = tuple(
                behavior.identifier((p.field("pattern") or p).text())
                for p in params.children()
                if p.is_named()
            )
        elif param := fn.field("parameter"):
            item.parameters = (behavior.identifier(param.text()),)
        if body := fn.field("body"):
            item.forwards = bool(re.fullmatch(r"\{\s*return\s+\w+\([\w,\s]*\)\s*;?\s*\}", body.text()))
        if name.startswith("use"):
            item.aliases.append(name[3:])
        if kind == "function":
            # Preserve nested declaration ownership for legacy impact, even before a call is known.
            for parent in decl.ancestors():
                if outer := owners.get(parent.range().start.index):
                    outer.refs.append(("inner", name))
                    break
        owners[decl.range().start.index] = item
        result.append(item)
    module_symbol = Symbol("module", "module", 1)
    routes: set[int] = set()
    for node in root.find_all(
        any=[
            {"kind": k}
            for k in (
                "object",
                "jsx_opening_element",
                "jsx_self_closing_element",
                "call_expression",
                "member_expression",
                "pair",
                "if_statement",
                "identifier",
                "template_string",
            )
        ]
    ):
        line = node.range().start.line + 1
        if node.kind() in ("jsx_opening_element", "jsx_self_closing_element", "identifier") and any(
            a.range().start.index in routes
            and a.kind() != "object"
            or a.kind() == "pair"
            and a.text().startswith(("element:", "Component:"))
            for a in node.ancestors()
        ):
            continue
        owner = next(
            (owners[i] for a in node.ancestors() if (i := a.range().start.index) in owners), module_symbol
        )
        kind = node.kind()
        text = node.text()
        if kind in ("jsx_opening_element", "jsx_self_closing_element", "object"):
            if kind == "object":
                text = " ".join(
                    c.text()
                    for c in node.children()
                    if c.kind() == "pair" and not c.text().startswith("children")
                )
            path = re.search(r"""\bpath\s*[:=]\s*(?:\{\s*)?['"]([^'"]+)""", text)
            component = re.search(r"(?:element|[Cc]omponent)\s*[:=]\s*(?:\{\s*)?<?([A-Z]\w*)", text)
            if path and component and (kind == "object" or text.startswith("<Route")):
                routes.add(node.range().start.index)
                route = Symbol("route", "/" + path[1].lstrip("/"), line)
                ref = imports.get(component[1], component[1])
                if not behavior.external(ref):
                    route.refs.append(("render", ref))
                result.append(route)
            elif tag_name := re.match(r"<([A-Z]\w*)", text):
                ref = imports.get(tag_name[1], tag_name[1])
                if not behavior.external(ref):
                    owner.refs.append(("render", ref))
            elif re.search(r"\brequired\b", text) and (
                field := re.search(r"""(?:name|id)=['"](\w+)""", text)
            ):
                owner.rules.append((field[1], "required", ""))
        elif kind == "identifier" and text in imports and not node.inside(kind="import_statement"):
            if not behavior.external(imports[text]):
                owner.refs.append(("import", imports[text]))
        elif kind == "template_string" and (tag := node.parent()) and tag.text().startswith("gql"):
            result.extend(graphql.extract(re.sub(r"\$\{[^}]*\}", "", text[1:-1]), line - 1))
        elif kind == "call_expression":
            if op := re.match(r"use(?:LazyQuery|Query|Mutation|Subscription)(?:<.*?>)?\(\s*(\w+)", text):
                owner.refs.append(("operation", op[1]))
            elif hook := re.match(r"use([A-Z]\w*?)(?:Query|Mutation|Subscription)\(", text):
                owner.refs.append(("operation", hook[1]))
            if text.startswith("import("):
                if target := re.match(r"""import\(['"]([^'"]+)['"]\)""", text):
                    owner.refs.append(("import", target[1] + "#" + target[1].split("/")[-1]))
                else:
                    result.append(Symbol("unresolved", f"dynamic import L{line}", line))
            for key, pattern in READS.items():
                if match := re.match(pattern, text, re.I):
                    reference = imports.get("use" + match[1], match[1]) if key == "store" else match[1]
                    owner.refs.append((key, reference))
                    if key not in ("store", "api"):
                        result.append(Symbol(key, match[1], line))
        elif kind == "member_expression" and (store := re.match(r"(\w*[Ss]tore)\.", text)):
            owner.refs.append(("store", store[1]))
        elif kind == "if_statement" and (condition := node.field("condition")):
            owner.refs.append(("guard", condition.text()))
            result.append(Symbol("guard", condition.text(), line))
        elif kind == "pair" and (field_node := node.field("key")) and (value := node.field("value")):
            field_name = field_node.text().strip("'\"")
            for rule, arg in re.findall(r"\.(min|max|regex|required|nonempty)\(([^)]*)\)", value.text()):
                owner.rules.append(
                    (field_name, "required" if rule == "nonempty" else rule, arg.split(",")[0])
                )
            if re.match(r"z\.\w+\(", value.text()) and ".optional(" not in value.text():
                owner.rules.append((field_name, "required", ""))
            for rule, arg in re.findall(r"\b(required|min|max|pattern)\s*:\s*([^,}]+)", value.text()):
                if arg.strip() != "false":
                    owner.rules.append((field_name, "regex" if rule == "pattern" else rule, arg.strip()))
    behavior.summarize(root, owners, imports)
    if module_symbol.refs or module_symbol.rules:
        result.append(module_symbol)
    return result
