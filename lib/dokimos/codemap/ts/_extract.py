"""Internal JS/TS symbol, route, validation, and behavior extractor."""

import re
from collections import Counter

from ast_grep_py import SgNode

from dokimos.codemap import graphql
from dokimos.codemap.ts import _behavior as behavior
from dokimos.codemap.ts._modules import (
    LITERAL_IMPORT,
    Bindings,
    client_argument,
    describe_root,
    dynamic_name,
    expression_value,
    gql_literal,
)
from dokimos.core.models import Effect, Symbol

READS = {
    "flag": re.compile(
        r"""(?:use(?:Feature)?Flag|isEnabled|hasFeature|isFeatureEnabled)\(['"]([\w.-]+)""", re.I
    ),
    "query_param": re.compile(
        r"""(?:params|searchParams|query|URLSearchParams\([^)]*\))\.get\(['"]([\w.-]+)""", re.I
    ),
    "storage_key": re.compile(r"""(?:local|session)Storage\.getItem\(['"]([\w.-]+)""", re.I),
    "store": re.compile(r"\buse(\w*Store)\(", re.I),
}
_JSX_TAG = re.compile(r"<([A-Z]\w*)")
_ZOD_RULE = re.compile(r"\.(min|max|regex|required|nonempty)\(([^)]*)\)")
_FORM_RULE = re.compile(r"\b(required|min|max|pattern)\s*:\s*([^,}]+)")
_OWNER_KINDS = frozenset({"function_declaration", "class_declaration", "variable_declarator"})
_DECL_KINDS = (
    "function_declaration class_declaration abstract_class_declaration variable_declarator enum_declaration"
).split()
_SCAN_KINDS = (
    "object jsx_opening_element jsx_self_closing_element call_expression member_expression pair if_statement"
).split()


def _extract_graphql_literal(node: SgNode, literal: SgNode, imports: dict[str, str]) -> list[Symbol]:
    lit_text = literal.text()
    lit_line = literal.range().start.line + 1
    substitutions = []
    if literal.kind() == "template_string":
        parts = list(lit_text[1:-1])
        for sub in literal.children():
            if sub.kind() == "template_substitution":
                expr = [x for x in sub.children() if x.is_named()]
                substitutions.append(
                    expr[0].text() if len(expr) == 1 and expr[0].kind() == "identifier" else "?"
                )
                start = sub.range().start.index - literal.range().start.index - 1
                for i in range(start, start + len(sub.text())):
                    if parts[i] != "\n":
                        parts[i] = " "
        source_doc = "".join(parts)
    else:
        source_doc = lit_text[1:-1].replace("\\n", "\n").replace("\\r", "\r").replace("\\t", "\t")
    doc = node.parent()
    var = doc.field("name") if doc and doc.kind() == "variable_declarator" else None
    found = []
    for document in graphql.extract(source_doc, lit_line - 1):
        if document.kind in ("operation", "fragment"):
            document.owner = str(lit_line)
            if var:
                document.aliases = [var.text()]
            document.fragments = [imports.get(x, x) for x in substitutions]
            if "?" in substitutions:
                document.issues.append("unsupported fragment interpolation")
        found.append(document)
    return found


def extract_root(root: SgNode, bindings: Bindings | None = None) -> list[Symbol]:
    result: list[Symbol] = []
    owners: dict[int, Symbol] = {}
    if bindings is None:
        info = describe_root(root, root.text())
        bindings = Bindings(
            imports={key: mod + "#" + name for key, (mod, name) in info.imports.items()},
            exports=info.local_exports(),
            documents=info.documents,
            routes=info.routes,
        )
    imports = bindings.imports

    def reference_to(owner: Symbol, handle: str, ref: str, kind: str = "render") -> None:
        owner.refs.append((kind, ref))
        if handle in bindings.wrapped and ref == bindings.lazy.get(handle, imports.get(handle)):
            owner.wrapped[ref] = bindings.wrapped[handle]

    declarations = root.find_all(any=[{"kind": k} for k in _DECL_KINDS])
    counts = Counter(ident.text() for d in declarations if (ident := d.field("name")))
    scopes: dict[str, dict[int, str]] = {}
    for decl in declarations:
        if not (ident := decl.field("name")) or ident.kind() not in {"identifier", "type_identifier"}:
            continue
        if decl.kind() in {"enum_declaration", "abstract_class_declaration"}:
            if ident.text() in bindings.exports and not decl.inside(kind="statement_block"):
                kind = "ts_enum" if decl.kind() == "enum_declaration" else "value"
                result.append(Symbol(kind, ident.text(), ident.range().start.line + 1))
            continue
        fn = decl.field("value") or decl
        name = ident.text()
        block = next((p for p in decl.ancestors() if p.kind() == "statement_block"), None)
        if block and name.endswith("Store") and decl.kind() == "variable_declarator":
            scopes.setdefault(name, {})[block.range().start.index] = ""
            continue
        if fn.kind() not in {
            "function_declaration",
            "function_expression",
            "arrow_function",
        } and not re.fullmatch(r"(?:[A-Z]|use[A-Z]).*|\w+(?:Schema|Store)", name):
            if (
                name in bindings.exports
                and name not in bindings.documents
                and (parent := decl.parent())
                and parent.children()[0].kind() == "const"
                and (stmt := parent.parent())
                and stmt.kind() in {"program", "export_statement"}
                and expression_value(fn).kind()
                in {"array", "object", "new_expression", "call_expression", "class"}
            ):
                result.append(Symbol("value", name, ident.range().start.line + 1))
            continue
        if name in bindings.documents:
            continue
        kind = "store" if name.endswith("Store") else "component" if name[0].isupper() else "symbol"
        if kind == "symbol" and not name.startswith("use") and not name.endswith("Schema"):
            kind = "function"
        if block and counts[name] > 1 and kind == "function":
            pos = block.range().start
            name = scopes.setdefault(name, {}).setdefault(
                pos.index, f"{name}_L{pos.line + 1}_C{pos.column + 1}"
            )
        item = Symbol(
            kind, name, ident.range().start.line + 1, exported=not block and name in bindings.exports
        )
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
    kinds = (*_SCAN_KINDS, "identifier") if imports else _SCAN_KINDS
    for node in root.find_all(any=[{"kind": k} for k in kinds]):
        kind = node.kind()
        text = node.text() if kind == "identifier" else ""
        if kind == "identifier" and text not in imports:
            continue
        check_route = kind in ("jsx_opening_element", "jsx_self_closing_element", "identifier")
        skip, owner = False, module_symbol
        for a in node.ancestors():
            akind = a.kind()
            if check_route and (
                (routes and akind != "object" and a.range().start.index in routes)
                or (akind == "pair" and (k := a.field("key")) and k.text() in ("element", "Component"))
            ):
                skip = True
                break
            if kind == "identifier" and (
                akind == "import_statement" or (computed and a.range().start.index in computed)
            ):
                skip = True
                break
            if owner is module_symbol and akind in _OWNER_KINDS:
                if found_owner := owners.get(a.range().start.index):
                    owner = found_owner
                    if not check_route:
                        break
        if skip:
            continue
        line = node.range().start.line + 1
        if kind in ("jsx_opening_element", "jsx_self_closing_element", "object"):
            if found := behavior.route_info(node, bindings.routes):
                path, branches, note = found
                routes.add(node.range().start.index)
                route = Symbol("route", path, line)
                if note:
                    route.issues.append(note)
                for handle, when in branches:
                    ref = imports.get(handle, handle)
                    reference_to(route, handle, ref)
                    if when:
                        route.effects.append(Effect(line, "renders", ref.rpartition("#")[2], when=when))
                result.append(route)
            elif kind != "object":
                text = node.text()
                if tag_name := _JSX_TAG.match(text):
                    reference_to(owner, tag_name[1], imports.get(tag_name[1], tag_name[1]))
                elif re.search(r"\brequired\b", text) and (
                    field := re.search(r"""(?:name|id)=['"](\w+)""", text)
                ):
                    owner.rules.append((field[1], "required", ""))
        elif kind == "identifier" and behavior.scoped(node, text, scopes) == text:
            reference_to(owner, text, imports[text], "import")
        elif kind == "call_expression":
            if literal := gql_literal(node):
                result.extend(_extract_graphql_literal(node, literal, imports))
                continue
            fn_node = node.field("function")
            called = fn_node.text() if fn_node else ""
            if owner is module_symbol and (called == "fetch" or called.startswith("axios.")):
                if request := behavior.called(node, owner, imports, declared, "", scopes, bindings.bases):
                    owner.effects.append(request)
            doc_arg = client_argument(node)
            if doc_arg == "?":
                owner.issues.append("computed operation document")
                computed.add(behavior.arguments(node)[0].range().start.index)
                continue
            if doc_arg or called in bindings.operations:
                owner.clients.append((line, called))
            if doc_arg:
                ref = "./#" + doc_arg if doc_arg in bindings.documents else imports.get(doc_arg, doc_arg)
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
            text = node.text()
            if text.startswith("import("):
                if target := LITERAL_IMPORT.fullmatch(text):
                    if owner.name not in bindings.lazy:
                        ref = bindings.dynamic.get(target[1], target[1] + "#" + dynamic_name(target[1]))
                        owner.refs.append(("import", ref))
                else:
                    result.append(
                        Symbol("unresolved", f"dynamic import L{line}", line, reason="nonliteral import")
                    )
            for key, pattern in READS.items():
                if match := pattern.match(text):
                    reference = imports.get("use" + match[1], match[1]) if key == "store" else match[1]
                    owner.refs.append((key, reference))
                    if key != "store":
                        result.append(Symbol(key, match[1], line))
        elif kind == "member_expression" and (store := re.match(r"(\w*[Ss]tore)\.", node.text())):
            if store[1] not in imports and behavior.scoped(node, store[1], scopes):
                owner.refs.append(("store", store[1]))
        elif kind == "if_statement" and (condition := node.field("condition")):
            owner.refs.append(("guard", condition.text()))
            result.append(Symbol("guard", condition.text(), line))
        elif kind == "pair" and (field_node := node.field("key")) and (value := node.field("value")):
            field_name, val_text = field_node.text().strip("'\""), value.text()
            for rule, arg in _ZOD_RULE.findall(val_text):
                owner.rules.append(
                    (field_name, "required" if rule == "nonempty" else rule, arg.split(",")[0])
                )
            if re.match(r"z\.\w+\(", val_text) and ".optional(" not in val_text:
                owner.rules.append((field_name, "required", ""))
            for rule, arg in _FORM_RULE.findall(val_text):
                if arg.strip() != "false":
                    owner.rules.append((field_name, "regex" if rule == "pattern" else rule, arg.strip()))
    behavior.summarize(root, owners, imports, scopes, bindings.bases)
    if module_symbol.refs or module_symbol.rules:
        result.append(module_symbol)
    if bindings.project_error:
        for symbol in result:
            if symbol.kind != "unresolved":
                symbol.issues.append(bindings.project_error)
    return result
