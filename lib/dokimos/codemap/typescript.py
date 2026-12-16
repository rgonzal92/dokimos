"""Associate JSX, calls and validation rules with the enclosing declaration."""

import re

from ast_grep_py import SgNode

from dokimos.codemap import behavior, graphql
from dokimos.codemap.modules import Bindings, client_argument, describe
from dokimos.core.models import Effect, Symbol

READS = {
    "flag": r"""(?:use(?:Feature)?Flag|isEnabled|hasFeature|isFeatureEnabled)\(['"]([\w.-]+)""",
    "query_param": r"""(?:params|searchParams|query|URLSearchParams\([^)]*\))\.get\(['"]([\w.-]+)""",
    "storage_key": r"""(?:local|session)Storage\.getItem\(['"]([\w.-]+)""",
    "store": r"\buse(\w*Store)\(",
    "api": r"""(?:fetch|axios\.\w+)\(\s*['"\x60]([^'"\x60?#]+)""",
}


def extract(root: SgNode, bindings: Bindings | None = None) -> list[Symbol]:
    result: list[Symbol] = []
    owners: dict[int, Symbol] = {}
    if bindings is None:
        info = describe(root.text())
        bindings = Bindings(
            imports={key: mod + "#" + name for key, (mod, name) in info.imports.items()},
            documents=info.documents,
        )
    imports = bindings.imports

    def reference_to(owner: Symbol, handle: str, ref: str, kind: str = "render") -> None:
        owner.refs.append((kind, ref))
        if handle in bindings.wrapped and ref == bindings.lazy.get(handle, imports.get(handle)):
            owner.wrapped[ref] = bindings.wrapped[handle]

    for decl in root.find_all(
        any=[
            {"kind": k}
            for k in ("function_declaration", "class_declaration", "variable_declarator", "enum_declaration")
        ]
    ):
        if not (ident := decl.field("name")) or ident.kind() not in {"identifier", "type_identifier"}:
            continue
        if decl.kind() == "enum_declaration":
            if (parent := decl.parent()) and parent.kind() == "export_statement":
                result.append(Symbol("ts_enum", ident.text(), ident.range().start.line + 1))
            continue
        fn = decl.field("value") or decl
        if fn.kind() not in {
            "function_declaration",
            "function_expression",
            "arrow_function",
        } and not re.fullmatch(r"(?:[A-Z]|use[A-Z]).*|\w+(?:Schema|Store)", ident.text()):
            continue
        name = ident.text()
        if name in bindings.documents:
            continue
        kind = "store" if name.endswith("Store") else "component" if name[0].isupper() else "symbol"
        if kind == "symbol" and not name.startswith("use") and not name.endswith("Schema"):
            kind = "function"
        item = Symbol(kind, name, ident.range().start.line + 1)
        if name in bindings.lazy:
            reference_to(item, name, bindings.lazy[name])
            item.effects.append(Effect(item.line, "renders", bindings.lazy[name].rpartition("#")[2]))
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
    declared = {item.name for item in owners.values()}
    module_symbol = Symbol("module", "module", 1)
    routes: set[int] = set()
    computed: set[int] = set()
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
                reference_to(route, component[1], imports.get(component[1], component[1]))
                result.append(route)
            elif tag_name := re.match(r"<([A-Z]\w*)", text):
                reference_to(owner, tag_name[1], imports.get(tag_name[1], tag_name[1]))
            elif re.search(r"\brequired\b", text) and (
                field := re.search(r"""(?:name|id)=['"](\w+)""", text)
            ):
                owner.rules.append((field[1], "required", ""))
        elif kind == "identifier" and text in imports and not node.inside(kind="import_statement"):
            if not computed or not any(a.range().start.index in computed for a in node.ancestors()):
                reference_to(owner, text, imports[text], "import")
        elif (
            kind == "template_string"
            and (tag := node.parent())
            and (gql := tag.field("function"))
            and gql.text() == "gql"
        ):
            substitutions = []
            parts = list(text[1:-1])
            for sub in node.children():
                if sub.kind() == "template_substitution":
                    expr = [x for x in sub.children() if x.is_named()]
                    substitutions.append(
                        expr[0].text() if len(expr) == 1 and expr[0].kind() == "identifier" else "?"
                    )
                    start = sub.range().start.index - node.range().start.index - 1
                    for i in range(start, start + len(sub.text())):
                        if parts[i] != "\n":
                            parts[i] = " "
            doc = tag.parent()
            var = doc.field("name") if doc and doc.kind() == "variable_declarator" else None
            for document in graphql.extract("".join(parts), line - 1):
                if document.kind in ("operation", "fragment"):
                    document.owner = str(line)
                    if var:
                        document.aliases = [var.text()]
                    document.fragments = [imports.get(x, x) for x in substitutions]
                    if "?" in substitutions:
                        document.issues.append("unsupported fragment interpolation")
                result.append(document)
        elif kind == "call_expression":
            fn_node = node.field("function")
            called = fn_node.text() if fn_node else ""
            doc_arg = client_argument(node)
            if doc_arg == "?":
                owner.issues.append("computed operation document")
                computed.add(behavior.arguments(node)[0].range().start.index)
                continue
            if doc_arg or called in bindings.operations:
                owner.clients.append((line, called))
            if doc_arg:
                ref = imports.get(doc_arg, doc_arg)
                if doc_arg in bindings.documents:
                    ref = "./#" + doc_arg
                owner.refs.append(("operation", ref))
            elif called in bindings.operations:
                owner.refs.append(("operation", bindings.operations[called]))
            elif hook := re.fullmatch(
                r"use([A-Z]\w*?)(?:LazyQuery|SuspenseQuery|Query|Mutation|Subscription)", called
            ):
                if called not in imports and called not in declared:
                    owner.refs.append(("operation", hook[1]))
                elif called in imports and imports[called] in bindings.errors:
                    owner.refs.append(("operation", imports[called]))
                else:
                    owner.issues.append("unresolved operation document")
            if text.startswith("import("):
                if target := re.fullmatch(r"""import\(\s*['"]([^'"]+)['"]\s*\)""", text):
                    if owner.name not in bindings.lazy:
                        owner.refs.append(("import", target[1] + "#" + target[1].split("/")[-1]))
                else:
                    result.append(
                        Symbol("unresolved", f"dynamic import L{line}", line, reason="nonliteral import")
                    )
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
    if bindings.project_error:
        for symbol in result:
            if symbol.kind != "unresolved":
                symbol.issues.append(bindings.project_error)
    return result
