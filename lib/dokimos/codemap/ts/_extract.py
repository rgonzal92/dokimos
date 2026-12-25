"""Internal JS/TS symbol, route, validation, and behavior extractor."""

import re
from collections import Counter
from collections.abc import Iterator
from typing import NamedTuple

from ast_grep_py import SgNode

from dokimos.codemap.ts import _behavior as behavior
from dokimos.codemap.ts import _calls, _controls, _documents, _fields, _guards, _inputs, _values
from dokimos.codemap.ts._modules import (
    LITERAL_IMPORT,
    Bindings,
    client_argument,
    dynamic_name,
    exported_value,
    gql_literal,
)
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import REDIRECTS, Effect, Symbol, package_import
from dokimos.core.sanitize import PERMISSION_CALL

_MODULE_CALLS = behavior.STORAGE_READ | behavior.STORAGE_WRITE | {"fetch"}
_POSSIBLE_READ = re.compile(r"import|(?:\w+\.)?(?:use|is|has)|(?:urlsearch|search)?params|query", re.I)
READS = {
    "flag": re.compile(
        r"""(?:\w+\.)?(?:use(?:Feature)?Flag|isEnabled|hasFeature|isFeatureEnabled)\(['"]([\w.-]+)""", re.I
    ),
    "query_param": re.compile(
        r"""(?:params|searchParams|query|URLSearchParams\([^)]*\))\.get\(['"]([\w.-]+)""", re.I
    ),
    "store": re.compile(r"\buse(\w*Store)\(", re.I),
}
_JSX_TAG_NAME = re.compile(r"[A-Z]\w*")
_DECL_NAME_RE = re.compile(r"(?:[A-Z]|use[A-Z]).*|\w+(?:Schema|Store)")
_FORWARD_RE = re.compile(r"\{\s*return\s+\w+\([\w,\s]*\)\s*;?\s*\}")
_STORE_MEM_RE = re.compile(r"(\w*[Ss]tore)\.")
_EVENT_ATTR = re.compile(r"on[A-Z]\w*")
_ROLE_CHECK = re.compile(r"\broles?\s*[!=]==?|[!=]==?\s*[\w.]*\broles?\b", re.I)
_DEEPEST = 200
_CONTROL_STATES = frozenset({"disabled", "readOnly", "hidden"})
# UI Text: visible labels, and string messages passed to calls that show them.
_TEXT_ATTRS = frozenset({"aria-label", "placeholder", "title", "alt", "label"})
_FN_KINDS = frozenset({"function_declaration", "function_expression", "arrow_function"})
_OWNER_KINDS = frozenset({"function_declaration", "class_declaration", "variable_declarator"})
_DECL_KINDS = (
    "function_declaration class_declaration abstract_class_declaration variable_declarator enum_declaration"
).split()


class _Ctx(NamedTuple):
    owner: Symbol
    module: Symbol
    blocks: tuple[int, ...] = ()
    in_route: bool = False
    in_pair: bool = False
    in_jsx: bool = False
    computed: bool = False
    parts: tuple[str, ...] = ()
    hidden: str = ""
    members: frozenset[str] = frozenset()
    binding: str = ""
    event: str = ""
    depth: int = 0

    @property
    def has_owner(self) -> bool:
        return self.owner is not self.module

    def when(self) -> str:
        joined = " && ".join(self.parts)
        return joined if len(joined) <= 240 else behavior.limited(self.module.issues, "condition exceeds 240")

    def emit(self, fact: Effect) -> None:
        if "?" in fact.when.replace("??", ""):
            fact.hidden = self.hidden
        elif self.members and fact.when:
            fact.guards = tuple(sorted(self.members))
        self.owner.effects.append(fact)

    def effect(self, node: SgNode, action: str, subject: str, value: str = "", binding: str = "") -> None:
        self.emit(Effect(node.range().start.line + 1, action, subject, value, self.when(), binding))


class _Extractor:
    def __init__(self, root: SgNode, bindings: Bindings) -> None:
        self.bindings = bindings
        self.imports = bindings.imports
        self.module = Symbol("module", "module", 1)
        self.result: list[Symbol] = []
        self.owners: dict[int, Symbol] = {}
        self.scopes: dict[str, dict[int, str]] = {}
        self.route_objects: set[int] = set()
        self.computed: set[int] = set()
        self.labels = _controls.Labels(self.module.issues)
        self.controls = _controls.Controls()
        self.inputs = _inputs.RouteInputs(self.imports)
        self.state = _guards.states(root)
        self.values = _values.Uses(_values.read(root), bindings.types, bindings.lists)
        self._declarations(root)

    def reference(self, owner: Symbol, handle: str, kind: str = "render", *, lazy: bool = False) -> str:
        bindings = self.bindings
        ref = bindings.lazy[handle] if lazy else self.imports.get(handle, handle)
        owner.refs.append((kind, ref))
        if handle in bindings.wrapped and ref == bindings.lazy.get(handle, self.imports.get(handle)):
            owner.wrapped[ref] = bindings.wrapped[handle]
        return ref

    def _declarations(self, root: SgNode) -> None:
        declarations = root.find_all(any=[{"kind": k} for k in _DECL_KINDS])
        counts = Counter(ident.text() for d in declarations if (ident := d.field("name")))
        for decl in declarations:
            if not (ident := decl.field("name")) or ident.kind() not in {"identifier", "type_identifier"}:
                continue
            name, line = ident.text(), ident.range().start.line + 1
            if decl.kind() in {"enum_declaration", "abstract_class_declaration"}:
                if name in self.bindings.exports and not decl.inside(kind="statement_block"):
                    kind = "ts_enum" if decl.kind() == "enum_declaration" else "value"
                    self.result.append(Symbol(kind, name, line, rules=self.values.rules(name)))
            else:
                self._declaration(decl, name, line, counts[name])
        self.result.extend(self.values.declared(self.bindings.exports))
        self.declared = {item.name for item in self.owners.values()}

    def _declaration(self, decl: SgNode, name: str, line: int, count: int) -> None:
        fn = decl.field("value") or decl
        parents = decl.ancestors()
        block = next((p for p in parents if p.kind() == "statement_block"), None)
        if block and name.endswith("Store") and decl.kind() == "variable_declarator":
            self.scopes.setdefault(name, {})[block.range().start.index] = ""
            return
        if name in self.bindings.documents:
            return
        if fn.kind() not in _FN_KINDS and not _DECL_NAME_RE.fullmatch(name):
            if name in self.bindings.exports and exported_value(decl, fn):
                self.result.append(Symbol("value", name, line))
            return
        if block and fn.kind() in {"string", "template_string"}:
            return
        kind = "store" if name.endswith("Store") else "component" if name[0].isupper() else "symbol"
        if kind == "symbol" and not name.startswith("use") and not name.endswith("Schema"):
            kind = "function"
            name = self._function_name(name, count, block, parents)
        item = Symbol(kind, name, line, exported=not block and name in self.bindings.exports)
        if name in self.bindings.lazy:
            ref = self.reference(item, name, lazy=True)
            item.effects.append(Effect(line, "renders", ref.rpartition("#")[2]))
        _inputs.parameters(item, fn, self.imports)
        _guards.rules(item, fn, self.state)
        if body := fn.field("body"):
            item.forwards = bool(_FORWARD_RE.fullmatch(body.text()))
        if name.startswith("use"):
            item.aliases.append(name[3:])
        self.owners[decl.range().start.index] = item
        self.result.append(item)

    def _function_name(self, name: str, count: int, block: SgNode | None, parents: list[SgNode]) -> str:
        if block and count > 1:
            pos = block.range().start
            name = self.scopes.setdefault(name, {}).setdefault(
                pos.index, f"{name}_L{pos.line + 1}_C{pos.column + 1}"
            )
        # Preserve nested declaration ownership for legacy impact, even before a call is known.
        for parent in parents:
            if parent.kind() in _OWNER_KINDS and (outer := self.owners.get(parent.range().start.index)):
                outer.refs.append(("inner", name))
                break
        return name

    def scoped(self, name: str, ctx: _Ctx) -> str:
        if table := self.scopes.get(name):
            for index in reversed(ctx.blocks):
                if index in table:
                    return table[index]
        return name

    def condition(self, item: Symbol, found: SgNode, text: str | None = None, category: str = "") -> None:
        if text is None:
            text = "(" + " ".join(found.text().split()) + ")"
        item.refs.append(("guard", text))
        reason, line = behavior.refusal(found), found.range().start.line + 1
        self.result.append(Symbol("guard", text, line, category=category, reason=reason))

    def route(self, node: SgNode, info: tuple[str, list[tuple[str, str]], str]) -> Symbol:
        path, branches, note = info
        line = node.range().start.line + 1
        if not path:
            return Symbol("route_gap", "unknown path", line, issues=[note])
        route = Symbol("route", path, line, issues=[note] if note else [])
        for handle, when in branches:
            ref = self.reference(route, handle)
            if when:
                route.effects.append(Effect(line, "renders", ref.rpartition("#")[2], when=when))
                route.effects[-1].hidden = behavior.route_hidden(node, when)
        return route

    def _jsx_opening(self, node: SgNode, ctx: _Ctx) -> _Ctx:
        tag = node.field("name")
        name = tag.text() if tag else ""
        if not ctx.in_route:
            wrappers = self.bindings.routes
            info = behavior.route_info(node, wrappers) if name == "Route" or name in wrappers else None
            if info:
                route = self.route(node, info)
                self.inputs.render(node, route, ctx.owner)
                for call in node.find_all(kind="call_expression"):
                    if (fn := call.field("function")) and PERMISSION_CALL.fullmatch(fn.text()):
                        self.condition(route, call)
                        self.reference(route, fn.text(), "call")
                self.result.append(route)
                ctx = ctx._replace(in_route=True)
            else:
                if match := _JSX_TAG_NAME.match(name):
                    self.reference(ctx.owner, match[0])
                _fields.jsx_rules(ctx.owner, node, name)
                self.controls.add(ctx.owner, node, name)
                _controls.name_pages(ctx.owner, node, name)
        target = self.imports.get(name, name)
        if name:
            ctx = ctx._replace(binding=behavior.identifier(target.rpartition("#")[-1]))
        mapped = name in REDIRECTS or name[:1].isupper() and not package_import(target)
        if ctx.has_owner and not ctx.in_pair and mapped:
            binding = behavior.render_binding(node, name, ctx.in_jsx)
            ctx.effect(node, "renders", ctx.binding, behavior.redirect(node, name), binding)
        return ctx

    def _jsx_attr(self, node: SgNode, ctx: _Ctx) -> _Ctx:
        children = node.children()
        attr, value = children[0].text(), children[-1]
        if attr in _TEXT_ATTRS and value.kind() == "string":
            self.labels.add(value.text()[1:-1], node)
        if not ctx.has_owner:
            return ctx
        element = node.parent()
        if attr in _CONTROL_STATES and element:
            state = " ".join(behavior.unwrap(value).text().split()) if len(children) > 1 else "true"
            self.condition(ctx.owner, node, f"{_controls.describe(element)} {attr} if {state}", attr)
        self._label(ctx.owner, element, value, attr)
        if len(children) < 2 or not _EVENT_ATTR.fullmatch(attr):
            return ctx._replace(event="") if ctx.event else ctx
        kids = value.children() if value.kind() == "jsx_expression" else ()
        target = self.scoped(_controls.handler(kids[1] if len(kids) == 3 else None), ctx)
        if target in self.declared or target in self.imports and not package_import(self.imports[target]):
            ref = self.imports.get(target, target)
            ctx.owner.refs.append(("event", ref))
            target = behavior.identifier(ref.rpartition("#")[-1])
        tag = element.field("name") if element else None
        control = behavior.identifier(tag.text()) if tag else "?"
        ctx.effect(node, "event", control + "." + behavior.identifier(attr), target)
        return ctx._replace(event=attr)

    def _label(self, owner: Symbol, element: SgNode | None, value: SgNode, attr: str = "") -> None:
        if element and element.kind() == "jsx_element":
            element = element.children()[0]
        if element and (text := _controls.chosen_label(element, value, attr)):
            self.condition(owner, value, text, "label")

    def _jsx(self, node: SgNode, kind: str, parent: str, ctx: _Ctx) -> _Ctx:
        if kind in {"jsx_opening_element", "jsx_self_closing_element"}:
            return self._jsx_opening(node, ctx)
        if kind == "jsx_attribute":
            return self._jsx_attr(node, ctx)
        if kind == "jsx_text":
            self.labels.add(node.text(), node)
        elif kind == "jsx_expression":
            if ctx.has_owner and parent == "jsx_element":
                ch = node.children()
                self._label(ctx.owner, node.parent(), node)
                if len(ch) == 3 and ch[1].kind() in {"identifier", "member_expression"}:
                    ctx.effect(node, "displays", behavior.expression(ch[1]))
            return ctx if ctx.in_jsx else ctx._replace(in_jsx=True)
        return ctx

    def _reads(self, owner: Symbol, text: str, line: int) -> None:
        if text.startswith("import("):
            if target := LITERAL_IMPORT.fullmatch(text):
                if owner.name not in self.bindings.lazy:
                    ref = self.bindings.dynamic.get(target[1], target[1] + "#" + dynamic_name(target[1]))
                    owner.refs.append(("import", ref))
            else:
                self.result.append(
                    Symbol("unresolved", f"dynamic import L{line}", line, reason="nonliteral import")
                )
        for key, pattern in READS.items():
            if match := pattern.match(text):
                reference = self.imports.get("use" + match[1], match[1]) if key == "store" else match[1]
                owner.refs.append((key, reference))
                if key != "store":
                    self.result.append(Symbol(key, match[1], line))

    def _call_facts(self, node: SgNode, ctx: _Ctx, called: str, line: int) -> None:
        if literal := gql_literal(node):
            self.result.extend(_documents.tagged(node, literal, self.imports))
            return
        if ctx.has_owner and not ctx.in_route:
            if PERMISSION_CALL.fullmatch(called):
                self.condition(ctx.owner, node)
            for arg in arguments(node):
                self._role(ctx.owner, arg)
        if _controls.MESSAGE_SINK.fullmatch(called) and (args := arguments(node)):
            self.labels.add(" ".join(x.text() for x in args[0].find_all(kind="string_fragment")), node)
        if called.rpartition(".")[2] == "register":
            _fields.register_rules(ctx.owner, arguments(node))
        doc = client_argument(node)
        if doc == "?":
            ctx.owner.issues.append("computed operation document")
            self.computed.add(arguments(node)[0].range().start.index)
        else:
            _documents.client(ctx.owner, line, called, doc, self.bindings, self.declared)
            if not called or _POSSIBLE_READ.match(called):
                self._reads(ctx.owner, node.text(), line)

    def _call(self, node: SgNode, ctx: _Ctx) -> None:
        line = node.range().start.line + 1
        fn = node.field("function")
        called = fn.text() if fn else ""
        self._call_facts(node, ctx, called, line)
        if not ctx.has_owner and called not in _MODULE_CALLS and not called.startswith("axios."):
            return
        fact = _calls.called(
            node, ctx.owner, self.bindings, self.declared, ctx.when, lambda name: self.scoped(name, ctx)
        )
        if not fact:
            return
        if called in behavior.STORAGE_READ and fact.subject != "?":
            ctx.owner.refs.append(("storage_key", fact.subject))
            self.result.append(Symbol("storage_key", fact.subject, line))
        if fact.action in {"calls", "requests"} and ctx.binding:
            fact.binding = ctx.binding
            self.inputs.remember(ctx.owner, node, fact)
        ctx.emit(fact)
        if fact.action == "sets" and ctx.event:
            ctx.owner.effects.append(
                Effect(line, "transition", ctx.event, f"{fact.subject}({fact.value})", fact.when)
            )
            ctx.owner.effects[-1].hidden = fact.hidden

    def _pair(self, node: SgNode, ctx: _Ctx) -> _Ctx:
        if (key := node.field("key")) and (value := node.field("value")):
            name = key.text().strip("'\"")
            _fields.pair_rules(ctx.owner, name, value)
            if (
                name in behavior.ROUTE_KEYS
                and (parent := node.parent())
                and parent.range().start.index in self.route_objects
            ):
                return ctx._replace(in_route=True, in_pair=True)
        return ctx

    def _role(self, owner: Symbol, node: SgNode | None, *, returned: bool = False) -> None:
        if node:
            expr = behavior.unwrap(node) if returned else node
            if expr.kind() == "binary_expression" and _ROLE_CHECK.search(node.text()):
                self.condition(owner, expr)

    def _assignment(self, node: SgNode, ctx: _Ctx) -> None:
        lhs = node.field("name") or node.field("left")
        rhs = node.field("value") or node.field("right")
        if node.kind() == "variable_declarator":
            self._role(ctx.owner, rhs)
        if lhs and rhs and rhs.kind() in {"binary_expression", "unary_expression", "member_expression"}:
            value = behavior.expression(rhs, issues=ctx.owner.issues)
            ctx.effect(node, "binds", behavior.identifier(lhs.text()), value)

    def _visit(self, node: SgNode, kind: str, ctx: _Ctx) -> _Ctx:
        owner = ctx.owner
        if kind == "object":
            if info := behavior.route_info(node, self.bindings.routes):
                self.route_objects.add(node.range().start.index)
                self.result.append(self.route(node, info))
        elif kind in {"string", "template_string"}:
            self.result.extend(_documents.inline(node, owner))
        elif kind == "call_expression":
            self._call(node, ctx)
        elif kind == "member_expression":
            if (
                (store := _STORE_MEM_RE.match(node.text()))
                and store[1] not in self.imports
                and self.scoped(store[1], ctx)
            ):
                owner.refs.append(("store", store[1]))
        elif kind == "pair":
            return self._pair(node, ctx)
        elif ctx.has_owner and kind in {"variable_declarator", "assignment_expression"}:
            self._assignment(node, ctx)
        elif ctx.has_owner:
            return self._statement(node, kind, ctx)
        return ctx

    def _statement(self, node: SgNode, kind: str, ctx: _Ctx) -> _Ctx:
        if kind == "return_statement" and len(ch := node.children()) > 1:
            self._role(ctx.owner, ch[1], returned=True)
            value = behavior.expression(ch[1], issues=ctx.owner.issues)
            if value != "?":
                ctx.effect(node, "returns", value)
        elif kind == "arrow_function":
            self._role(ctx.owner, node.field("body"))
        elif kind == "throw_statement":
            ctx.effect(node, "throws", "error")
        elif kind in behavior._OPAQUE_KINDS:
            return ctx._replace(parts=(*ctx.parts, "?"), hidden=behavior.sealed(ctx.hidden, node))
        return ctx

    def _block(self, node: SgNode, ctx: _Ctx) -> Iterator[tuple[SgNode, _Ctx]]:
        if self.scopes:
            ctx = ctx._replace(blocks=(*ctx.blocks, node.range().start.index))
        prior: list[str] = []
        members = set(ctx.members)
        current = ctx
        for child in node.children():
            if not child.is_named():
                continue
            yield child, current
            if ctx.has_owner:
                before = len(prior)
                behavior.block_exit_step(child, prior, members)
                if len(prior) != before:
                    current = ctx._replace(parts=(*ctx.parts, *reversed(prior)), members=frozenset(members))
                    current = current._replace(hidden=behavior.sealed(current.hidden, child))

    def _branches(self, node: SgNode, ctx: _Ctx) -> Iterator[tuple[SgNode, _Ctx]]:
        owner = ctx.owner
        if node.kind() == "if_statement" and (condition := node.field("condition")):
            self.condition(owner, node, condition.text())
        parts, keys = behavior.guard_parts(node, owner.issues) if ctx.has_owner else ({}, set())
        first = len(owner.effects)
        for child in node.children():
            if not child.is_named():
                continue
            current = ctx
            if child in parts:
                current = ctx._replace(parts=(*ctx.parts, parts[child]), members=ctx.members.union(keys))
                current = current._replace(hidden=behavior.sealed(ctx.hidden, node))
            yield child, current
        for key in sorted(keys.difference(k for e in owner.effects[first:] for k in e.guards)):
            issues = ["limit: guard with no effect found"]
            self.result.append(Symbol("guard_site", key, node.range().start.line + 1, issues=issues))

    def _identifier(self, node: SgNode, ctx: _Ctx) -> None:
        if self.imports and not ctx.in_route and not ctx.computed:
            text = node.text()
            if text in self.imports and self.scoped(text, ctx) == text:
                self.reference(ctx.owner, text, "import")

    def _nested(self, node: SgNode, kind: str, ctx: _Ctx) -> Iterator[tuple[SgNode, _Ctx]]:
        if kind in {"statement_block", "if_statement"}:
            if ctx.depth == _DEEPEST:
                behavior.limited(self.module.issues, f"blocks nested past {_DEEPEST}")
                return iter(())
            ctx = ctx._replace(depth=ctx.depth + 1)
        return self._block(node, ctx) if kind == "statement_block" else self._branches(node, ctx)

    def walk(self, node: SgNode, ctx: _Ctx) -> None:
        """Visit the whole tree. Its depth is source text, so it must not use the call stack."""
        open_nodes = [self._steps(node, ctx, "")]
        while open_nodes:
            if step := next(open_nodes[-1], None):
                open_nodes.append(self._steps(*step))
            else:
                open_nodes.pop()

    def _steps(self, node: SgNode, ctx: _Ctx, parent: str) -> Iterator[tuple[SgNode, _Ctx, str]]:
        """Record one node, then give each child to visit before the next is worked out."""
        kind = node.kind()
        if kind == "import_statement":
            return
        if self.computed and not ctx.computed and node.range().start.index in self.computed:
            ctx = ctx._replace(computed=True)
        if ctx.has_owner:
            self.values.visit(ctx.owner, node, kind, in_jsx=ctx.in_jsx)
        if kind == "identifier":
            self._identifier(node, ctx)
            return
        if kind in {"statement_block", "if_statement", "ternary_expression", "binary_expression"}:
            for child, current in self._nested(node, kind, ctx):
                yield child, current, kind
            return
        ctx = self._jsx(node, kind, parent, ctx) if kind.startswith("jsx_") else self._visit(node, kind, ctx)
        if kind in _OWNER_KINDS and (owner := self.owners.get(node.range().start.index)):
            ctx = ctx._replace(owner=owner, parts=(), hidden="", members=frozenset(), binding="", event="")
        elif kind == "variable_declarator" and (name := node.field("name")):
            ctx = ctx._replace(binding=behavior.identifier(name.text()))
        for child in _values.items(node):
            yield child, ctx, kind


def extract_root(root: SgNode, bindings: Bindings) -> list[Symbol]:
    extract = _Extractor(root, bindings)
    module = extract.module
    extract.walk(root, _Ctx(module, module))
    if module.issues or module.refs or module.rules or module.effects:
        extract.result.append(module)
    if bindings.project_error:
        for symbol in extract.result:
            if symbol.kind != "unresolved":
                symbol.issues.append(bindings.project_error)
    extract.controls.finish()
    return behavior.single_guards(extract.result) + extract.labels.texts
