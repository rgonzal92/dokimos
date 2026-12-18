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
from dokimos.core.models import Effect, Symbol, package_import
from dokimos.core.sanitize import PERMISSION_CALL, private

READS = {
    "flag": re.compile(
        r"""(?:\w+\.)?(?:use(?:Feature)?Flag|isEnabled|hasFeature|isFeatureEnabled)\(['"]([\w.-]+)""", re.I
    ),
    "query_param": re.compile(
        r"""(?:params|searchParams|query|URLSearchParams\([^)]*\))\.get\(['"]([\w.-]+)""", re.I
    ),
    "storage_key": re.compile(r"""(?:local|session)Storage\.getItem\(['"]([\w.-]+)""", re.I),
    "store": re.compile(r"\buse(\w*Store)\(", re.I),
}
_JSX_TAG_NAME = re.compile(r"[A-Z]\w*")
_ZOD_RULE = re.compile(r"(?<!\bMath)\.(min|max|regex|required|nonempty|email|positive|int|url)\(([^)]*)\)")
_FORM_RULE = re.compile(r"\b(required|min|max|pattern)\s*:\s*([^,}]+)")
_DECL_NAME_RE = re.compile(r"(?:[A-Z]|use[A-Z]).*|\w+(?:Schema|Store)")
_FORWARD_RE = re.compile(r"\{\s*return\s+\w+\([\w,\s]*\)\s*;?\s*\}")
_HOOK_RE = re.compile(r"use([A-Z]\w*?)(?:LazyQuery|SuspenseQuery|Query|Mutation|Subscription)")
_FIELD_ATTR = re.compile(r"\b(?:required|minLength|maxLength)\b")
_FIELD_RE = re.compile(r"""(?:name|id)=['"](\w+)""")
_STORE_MEM_RE = re.compile(r"(\w*[Ss]tore)\.")
_ZOD_CALL_RE = re.compile(r"z\.\w+\(")
_ROLE_CHECK = re.compile(r"\broles?\s*[!=]==?|[!=]==?\s*[\w.]*\broles?\b", re.I)
_REGISTER_RULES = {
    "required": "required",
    "minLength": "min",
    "maxLength": "max",
    "min": "min",
    "max": "max",
    "pattern": "regex",
}
_CONTROL_STATES = frozenset({"disabled", "readOnly", "hidden"})
# UI Text: visible labels, and string messages passed to calls that show them.
_TEXT_ATTRS = frozenset({"aria-label", "placeholder", "title", "alt", "label"})
_MESSAGE_SINK = re.compile(
    r"(?:\w+\.)*(?:toast|notify|message|notification|snackbar|enqueueSnackbar)(?:\.\w+)?"
    r"|alert|confirm|set\w*(?:Error|Message|Notice|Status|Toast)"
)
_TEXT_LIMIT, _TEXT_LENGTH = 60, 80
_FN_KINDS = frozenset({"function_declaration", "function_expression", "arrow_function"})
_OWNER_KINDS = frozenset({"function_declaration", "class_declaration", "variable_declarator"})
_DECL_KINDS = (
    "function_declaration class_declaration abstract_class_declaration variable_declarator enum_declaration"
).split()


def _control(element: SgNode) -> str:
    """A control's tag and its id, name, label or own text, such as `button (Save changes)`."""
    props = behavior.properties(element)
    label = next(
        (
            v.text()[1:-1]
            for k in ("id", "name", "aria-label")
            if (v := props.get(k)) and v.kind() == "string"
        ),
        "",
    )
    if not label and (parent := element.parent()) and parent.kind() == "jsx_element":
        label = " ".join(c.text() for c in parent.children() if c.kind() == "jsx_text")
    label = " ".join(label.split())[:40]
    tag = element.field("name")
    return (tag.text() if tag else "?") + (f" ({label})" if label else "")


def _register_rules(owner: Symbol, args: list[SgNode]) -> None:
    """Form-library rules such as `register("email", {required: true, maxLength: 80})`."""
    if len(args) < 2 or args[0].kind() != "string" or args[1].kind() != "object":
        return
    for key, value in behavior.properties(args[1]).items():
        if rule := _REGISTER_RULES.get(key):
            value = behavior.properties(value).get("value", value) if value.kind() == "object" else value
            if value.text() != "false":
                owner.rules.append((args[0].text()[1:-1], rule, "" if rule == "required" else value.text()))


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
        block: SgNode | None = None
        outer_owner: Symbol | None = None
        for p in decl.ancestors():
            pk = p.kind()
            if block is None and pk == "statement_block":
                block = p
            if outer_owner is None and pk in _OWNER_KINDS:
                outer_owner = owners.get(p.range().start.index)
            if block is not None and outer_owner is not None:
                break
        if block and name.endswith("Store") and decl.kind() == "variable_declarator":
            scopes.setdefault(name, {})[block.range().start.index] = ""
            continue
        if fn.kind() not in _FN_KINDS and not _DECL_NAME_RE.fullmatch(name):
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
            btext = body.text()
            if btext.startswith("{") and "return" in btext and _FORWARD_RE.fullmatch(btext):
                item.forwards = True
        if name.startswith("use"):
            item.aliases.append(name[3:])
        if kind == "function" and outer_owner is not None:
            # Preserve nested declaration ownership for legacy impact, even before a call is known.
            outer_owner.refs.append(("inner", name))
        owners[decl.range().start.index] = item
        result.append(item)
    declared = {item.name for item in owners.values()}
    module_symbol = Symbol("module", "module", 1)
    has_imports = bool(imports)
    has_route_wrappers = bool(bindings.routes)
    has_scopes = bool(scopes)
    computed: set[int] = set()

    def scoped_fast(name: str, scope_blocks: tuple[int, ...]) -> str:
        if not has_scopes or name not in scopes:
            return name
        table = scopes[name]
        for bidx in reversed(scope_blocks):
            if bidx in table:
                return table[bidx]
        return name

    def format_when(parts: tuple[str, ...]) -> str:
        if not parts:
            return ""
        joined = " && ".join(parts)
        return joined if len(joined) <= 240 else "?"

    def emit(item: Symbol, fact: Effect | None, members: frozenset[str]) -> None:
        if fact:
            if members and fact.when and "?" not in fact.when.replace("??", ""):
                fact.guards = tuple(sorted(members))
            item.effects.append(fact)

    texts: list[Symbol] = []

    def add_text(text: str, found: SgNode) -> None:
        text = " ".join(text.split())
        if len(text) > _TEXT_LENGTH:
            text = text[:_TEXT_LENGTH].rpartition(" ")[0] or text[:_TEXT_LENGTH]
        if len(texts) < _TEXT_LIMIT and re.search(r"[^\W\d_]", text) and not private(text):
            texts.append(Symbol("ui_text", text, found.range().start.line + 1))

    def add_condition(item: Symbol, found: SgNode, text: str = "") -> None:
        text = text or "(" + " ".join(found.text().split()) + ")"
        item.refs.append(("guard", text))
        result.append(Symbol("guard", text, found.range().start.line + 1))

    def walk(
        node: SgNode,
        owner: Symbol,
        has_owner: bool,
        in_route: bool,
        in_pair_route: bool,
        in_jsx_expr: bool,
        in_computed: bool,
        cond_parts: tuple[str, ...],
        cond_members: frozenset[str],
        scope_blocks: tuple[int, ...],
        parent_kind: str,
        call_binding: str,
        event_attr: str,
    ) -> None:
        kind = node.kind()
        if kind == "import_statement":
            return
        if computed and not in_computed and node.range().start.index in computed:
            in_computed = True

        child_owner, child_has_owner = owner, has_owner
        child_cond_parts, child_cond_members = cond_parts, cond_members
        child_call_binding, child_event_attr = call_binding, event_attr
        if kind in _OWNER_KINDS and (found_owner := owners.get(node.range().start.index)):
            child_owner, child_has_owner = found_owner, True
            child_cond_parts, child_cond_members = (), frozenset()
            child_call_binding, child_event_attr = "", ""

        skip_route = in_route or in_pair_route
        route_matched = False

        if kind == "identifier":
            if has_imports and not skip_route and not in_computed:
                text = node.text()
                if text in imports and scoped_fast(text, scope_blocks) == text:
                    reference_to(owner, text, imports[text], "import")
            return

        if kind in ("jsx_opening_element", "jsx_self_closing_element"):
            tag = node.field("name")
            tname = tag.text() if tag else ""
            if not skip_route:
                found_route = (
                    behavior.route_info(node, bindings.routes)
                    if tname == "Route" or (has_route_wrappers and tname in bindings.routes)
                    else None
                )
                if found_route:
                    route_matched = True
                    line = node.range().start.line + 1
                    path, branches, note = found_route
                    route = Symbol("route", path, line)
                    if note:
                        route.issues.append(note)
                    for handle, when in branches:
                        ref = imports.get(handle, handle)
                        reference_to(route, handle, ref)
                        if when:
                            route.effects.append(Effect(line, "renders", ref.rpartition("#")[2], when=when))
                    for call in node.find_all(kind="call_expression"):
                        if (fn := call.field("function")) and PERMISSION_CALL.fullmatch(fn.text()):
                            add_condition(route, call)
                            reference_to(route, fn.text(), imports.get(fn.text(), fn.text()), "call")
                    result.append(route)
                else:
                    if tag_match := _JSX_TAG_NAME.match(tname):
                        reference_to(owner, tag_match[0], imports.get(tag_match[0], tag_match[0]))
                    if _FIELD_ATTR.search(ntext := node.text()) and (field := _FIELD_RE.search(ntext)):
                        props = behavior.properties(node)
                        for attr, rule in (
                            ("required", "required"),
                            ("minLength", "min"),
                            ("maxLength", "max"),
                        ):
                            if (value := props.get(attr)) and value.text() != "false":
                                owner.rules.append(
                                    (field[1], rule, "" if rule == "required" else value.text())
                                )
            if has_owner and tname and tname[0].isupper() and not package_import(imports.get(tname, "")):
                line = node.range().start.line + 1
                ntext = node.text()
                if "{" in ntext:
                    bound = " ".join(
                        behavior.identifier(n.text())
                        for n in node.find_all(kind="identifier")
                        if in_jsx_expr or n.inside(kind="jsx_expression")
                    )[:256]
                else:
                    bound = behavior.identifier(tname.partition(".")[0])[:256] if in_jsx_expr else ""
                emit(
                    owner,
                    Effect(
                        line,
                        "renders",
                        behavior.identifier(imports.get(tname, tname).rpartition("#")[-1]),
                        when=format_when(cond_parts),
                        binding=bound,
                    ),
                    cond_members,
                )
            if tname:
                child_call_binding = behavior.identifier(imports.get(tname, tname).rpartition("#")[-1])

        elif kind == "object":
            if found_route := behavior.route_info(node, bindings.routes):
                line = node.range().start.line + 1
                path, branches, note = found_route
                route = Symbol("route", path, line)
                if note:
                    route.issues.append(note)
                for handle, when in branches:
                    ref = imports.get(handle, handle)
                    reference_to(route, handle, ref)
                    if when:
                        route.effects.append(Effect(line, "renders", ref.rpartition("#")[2], when=when))
                result.append(route)

        elif kind == "call_expression":
            line = node.range().start.line + 1
            if literal := gql_literal(node):
                result.extend(_extract_graphql_literal(node, literal, imports))
            else:
                fn_node = node.field("function")
                called = fn_node.text() if fn_node else ""
                if has_owner and not skip_route and PERMISSION_CALL.fullmatch(called):
                    add_condition(owner, node)
                if _MESSAGE_SINK.fullmatch(called) and (args := behavior.arguments(node)):
                    add_text(" ".join(x.text() for x in args[0].find_all(kind="string_fragment")), node)
                if called.rpartition(".")[2] == "register":
                    _register_rules(owner, behavior.arguments(node))
                if not has_owner and (called == "fetch" or called.startswith("axios.")):
                    if request := behavior.called(node, owner, imports, declared, "", scopes, bindings.bases):
                        owner.effects.append(request)
                doc_arg = client_argument(node)
                if doc_arg == "?":
                    owner.issues.append("computed operation document")
                    computed.add(behavior.arguments(node)[0].range().start.index)
                else:
                    if doc_arg or called in bindings.operations:
                        owner.clients.append((line, called))
                    if doc_arg:
                        ref = (
                            "./#" + doc_arg
                            if doc_arg in bindings.documents
                            else imports.get(doc_arg, doc_arg)
                        )
                        owner.refs.append(("operation", ref))
                    elif called in bindings.operations:
                        owner.refs.append(("operation", bindings.operations[called]))
                    elif hook := _HOOK_RE.fullmatch(called):
                        if called not in imports and called not in declared:
                            owner.refs.append(("operation", hook[1]))
                        elif called in imports and imports[called] in bindings.errors:
                            owner.refs.append(("operation", imports[called]))
                        else:
                            owner.issues.append("unresolved operation document")
                    ntext = node.text()
                    if ntext.startswith("import("):
                        if dyn_target := LITERAL_IMPORT.fullmatch(ntext):
                            if owner.name not in bindings.lazy:
                                ref = bindings.dynamic.get(
                                    dyn_target[1], dyn_target[1] + "#" + dynamic_name(dyn_target[1])
                                )
                                owner.refs.append(("import", ref))
                        else:
                            result.append(
                                Symbol(
                                    "unresolved", f"dynamic import L{line}", line, reason="nonliteral import"
                                )
                            )
                    for key, pattern in READS.items():
                        if match := pattern.match(ntext):
                            reference = (
                                imports.get("use" + match[1], match[1]) if key == "store" else match[1]
                            )
                            owner.refs.append((key, reference))
                            if key != "store":
                                result.append(Symbol(key, match[1], line))
            if has_owner:
                fact = behavior.called(
                    node, owner, imports, declared, lambda: format_when(cond_parts), scopes, bindings.bases
                )
                if fact and fact.action in {"calls", "requests"} and call_binding:
                    fact.binding = call_binding
                emit(owner, fact, cond_members)
                if fact and fact.action == "sets" and event_attr:
                    owner.effects.append(
                        Effect(line, "transition", event_attr, f"{fact.subject}({fact.value})", fact.when)
                    )

        elif kind == "member_expression":
            if (store_m := _STORE_MEM_RE.match(node.text())) and (
                store_m[1] not in imports and scoped_fast(store_m[1], scope_blocks)
            ):
                owner.refs.append(("store", store_m[1]))

        elif kind == "if_statement":
            if condition := node.field("condition"):
                line = node.range().start.line + 1
                ctext = condition.text()
                owner.refs.append(("guard", ctext))
                result.append(Symbol("guard", ctext, line))

        elif kind == "pair":
            if (field_node := node.field("key")) and (value := node.field("value")):
                raw_key = field_node.text()
                field_name, val_text = raw_key.strip("'\""), value.text()
                for rule, arg in _ZOD_RULE.findall(val_text):
                    owner.rules.append(
                        (field_name, "required" if rule == "nonempty" else rule, arg.split(",")[0])
                    )
                if _ZOD_CALL_RE.match(val_text) and ".optional(" not in val_text:
                    owner.rules.append((field_name, "required", ""))
                for rule, arg in _FORM_RULE.findall(val_text):
                    if arg.strip() != "false":
                        owner.rules.append((field_name, "regex" if rule == "pattern" else rule, arg.strip()))
                if raw_key in ("element", "Component"):
                    in_pair_route = True

        elif kind == "jsx_text":
            add_text(node.text(), node)

        elif kind == "jsx_attribute":
            ch = node.children()
            if ch[0].text() in _TEXT_ATTRS and ch[-1].kind() == "string":
                add_text(ch[-1].text()[1:-1], node)
            if has_owner:
                attr_name = ch[0].text()
                if attr_name in _CONTROL_STATES and (element := node.parent()):
                    state = " ".join(behavior.unwrap(ch[-1]).text().split()) if len(ch) > 1 else "true"
                    add_condition(owner, node, f"{_control(element)} {attr_name} if {state}")
                if (
                    len(ch) >= 2
                    and attr_name.startswith("on")
                    and behavior._EVENT_ATTR.match(attr_name + "=")
                ):
                    child_event_attr = attr_name
                    val = ch[-1]
                    handler = (
                        val.children()[1]
                        if val.kind() == "jsx_expression" and len(val.children()) == 3
                        else None
                    )
                    target = behavior.expression(handler)
                    if handler and handler.kind() == "arrow_function" and (body := handler.field("body")):
                        if fn := body.field("function"):
                            target = behavior.identifier(fn.text())
                    target = scoped_fast(target, scope_blocks)
                    if target in declared or target in imports and not package_import(imports[target]):
                        owner.refs.append(("event", imports.get(target, target)))
                        target = behavior.identifier(imports.get(target, target).rpartition("#")[-1])
                    element = node.parent()
                    tag = element.field("name") if element else None
                    control = behavior.identifier(tag.text()) if tag else "?"
                    line = node.range().start.line + 1
                    emit(
                        owner,
                        Effect(
                            line,
                            "event",
                            control + "." + behavior.identifier(attr_name),
                            target,
                            format_when(cond_parts),
                        ),
                        cond_members,
                    )
                else:
                    child_event_attr = ""

        elif kind == "jsx_expression":
            if has_owner and parent_kind == "jsx_element":
                ch = node.children()
                if len(ch) == 3 and ch[1].kind() in {"identifier", "member_expression"}:
                    line = node.range().start.line + 1
                    emit(
                        owner,
                        Effect(line, "displays", behavior.expression(ch[1]), when=format_when(cond_parts)),
                        cond_members,
                    )

        elif kind == "return_statement":
            if has_owner and len(ch := node.children()) > 1:
                if _ROLE_CHECK.search(ch[1].text()) and behavior.unwrap(ch[1]).kind() == "binary_expression":
                    add_condition(owner, behavior.unwrap(ch[1]))
                res_expr = behavior.expression(ch[1])
                if res_expr != "?":
                    line = node.range().start.line + 1
                    emit(owner, Effect(line, "returns", res_expr, when=format_when(cond_parts)), cond_members)

        elif kind == "arrow_function":
            body = node.field("body")
            if has_owner and body and _ROLE_CHECK.search(body.text()) and body.kind() == "binary_expression":
                add_condition(owner, body)

        elif kind == "throw_statement":
            if has_owner:
                line = node.range().start.line + 1
                emit(owner, Effect(line, "throws", "error", when=format_when(cond_parts)), cond_members)

        elif kind in {"variable_declarator", "assignment_expression"}:
            if has_owner:
                lhs = node.field("name") or node.field("left")
                rhs = node.field("value") or node.field("right")
                if kind == "variable_declarator" and rhs and rhs.kind() == "binary_expression":
                    if _ROLE_CHECK.search(rhs.text()):
                        add_condition(owner, rhs)
                if (
                    lhs
                    and rhs
                    and rhs.kind() in {"binary_expression", "unary_expression", "member_expression"}
                ):
                    line = node.range().start.line + 1
                    emit(
                        owner,
                        Effect(
                            line,
                            "binds",
                            behavior.identifier(lhs.text()),
                            behavior.expression(rhs),
                            format_when(cond_parts),
                        ),
                        cond_members,
                    )
            if kind == "variable_declarator" and child_owner is owner and (decl_name := node.field("name")):
                child_call_binding = behavior.identifier(decl_name.text())

        next_in_route = in_route or route_matched
        next_in_jsx_expr = in_jsx_expr or kind == "jsx_expression"

        if kind == "statement_block":
            next_blocks = (*scope_blocks, node.range().start.index) if has_scopes else scope_blocks
            block_parts: list[str] = []
            acc_members = set(child_cond_members)
            for child in node.children():
                if not child.is_named():
                    continue
                cur_parts = (*child_cond_parts, *reversed(block_parts)) if block_parts else child_cond_parts
                walk(
                    child,
                    child_owner,
                    child_has_owner,
                    next_in_route,
                    in_pair_route,
                    next_in_jsx_expr,
                    in_computed,
                    cur_parts,
                    frozenset(acc_members),
                    next_blocks,
                    kind,
                    child_call_binding,
                    child_event_attr,
                )
                if child_has_owner:
                    behavior.block_exit_step(child, block_parts, acc_members)
            return

        if kind in {"if_statement", "ternary_expression"}:
            conseq = node.field("consequence")
            alt = node.field("alternative")
            cond_node = node.field("condition")
            for child in node.children():
                if not child.is_named():
                    continue
                if child_has_owner and (child == conseq or child == alt):
                    m = set(child_cond_members)
                    cstr = behavior.expression(cond_node, members=m)
                    cparts = (*child_cond_parts, cstr if child == conseq else f"!({cstr})")
                    cmem = frozenset(m)
                else:
                    cparts, cmem = child_cond_parts, child_cond_members
                walk(
                    child,
                    child_owner,
                    child_has_owner,
                    next_in_route,
                    in_pair_route,
                    next_in_jsx_expr,
                    in_computed,
                    cparts,
                    cmem,
                    scope_blocks,
                    kind,
                    child_call_binding,
                    child_event_attr,
                )
            return

        if kind == "binary_expression":
            right = node.field("right")
            op = node.field("operator")
            op_text = op.text() if op else ""
            is_short = op_text in {"&&", "||", "??"}
            for child in node.children():
                if not child.is_named():
                    continue
                if child_has_owner and is_short and child == right:
                    m = set(child_cond_members)
                    left = behavior.expression(node.field("left"), members=m)
                    frag = {"&&": left, "||": f"!({left})", "??": f"nullish({left})"}[op_text]
                    cparts, cmem = (*child_cond_parts, frag), frozenset(m)
                else:
                    cparts, cmem = child_cond_parts, child_cond_members
                walk(
                    child,
                    child_owner,
                    child_has_owner,
                    next_in_route,
                    in_pair_route,
                    next_in_jsx_expr,
                    in_computed,
                    cparts,
                    cmem,
                    scope_blocks,
                    kind,
                    child_call_binding,
                    child_event_attr,
                )
            return

        if child_has_owner and kind in behavior._OPAQUE_KINDS:
            child_cond_parts = (*child_cond_parts, "?")

        for child in node.children():
            if child.is_named():
                walk(
                    child,
                    child_owner,
                    child_has_owner,
                    next_in_route,
                    in_pair_route,
                    next_in_jsx_expr,
                    in_computed,
                    child_cond_parts,
                    child_cond_members,
                    scope_blocks,
                    kind,
                    child_call_binding,
                    child_event_attr,
                )

    walk(root, module_symbol, False, False, False, False, False, (), frozenset(), (), "", "", "")
    if module_symbol.refs or module_symbol.rules:
        result.append(module_symbol)
    if bindings.project_error:
        for symbol in result:
            if symbol.kind != "unresolved":
                symbol.issues.append(bindings.project_error)
    return result + texts
