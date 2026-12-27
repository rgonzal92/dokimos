"""Discover JS/TS imports, exports, and declarations in a single source file."""

import posixpath as pp
import re
from collections.abc import Iterator

import msgspec
from ast_grep_py import SgNode

from dokimos.codemap.ts import _values
from dokimos.codemap.ts._behavior import forwarding_route
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import AliasOrigin
from dokimos.core.sanitize import PRIVATE

_TYPE_ONLY = re.compile(r"(?:import\s+type|export\s+(?:type|interface))\b")
_EXPORT_EQUALS = re.compile(r"export\s*=")
LITERAL_IMPORT = re.compile(r"""import\(\s*['"]([^'"]+)['"]\s*\)""")


def dynamic_name(module: str) -> str:
    name = pp.basename(module)
    return name if name.isidentifier() else "*"


class Module(msgspec.Struct, omit_defaults=True):
    imports: dict[str, tuple[str, str]] = {}
    exports: dict[str, tuple[str, str]] = {}
    stars: list[str] = []
    wrapped: int = 0
    wrapper: str = ""
    unknown_default: bool = False
    unsupported_instance: bool = False
    fields: dict[str, dict[str, str]] = {}
    types: set[str] = set()
    uncertain: set[str] = set()
    declarations: bool = False
    incomplete: bool = False
    hooks: dict[str, str] = {}
    bases: dict[str, str] = {}
    routes: dict[str, tuple[str, str]] = {}
    documents: set[str] = set()
    lists: dict[str, str] = {}
    valued: set[str] = set()
    type_imports: dict[str, tuple[str, str]] = {}
    lazy: dict[str, str] = {}
    dynamic: list[str] = []
    signature: str = ""
    aliases: dict[str, list[AliasOrigin]] = {}
    errors: dict[str, str] = {}

    def local_exports(self) -> set[str]:
        return {key for module, key in self.exports.values() if not module and key not in self.imports}

    def same_interface(self, other: "Module") -> bool:
        return (
            msgspec.structs.replace(
                self, signature=other.signature, aliases=other.aliases, errors=other.errors
            )
            == other
        )


class Bindings(msgspec.Struct, omit_defaults=True):
    imports: dict[str, str] = {}
    exports: set[str] = set()
    operations: dict[str, str] = {}
    lazy: dict[str, str] = {}
    dynamic: dict[str, str] = {}
    aliases: dict[str, list[AliasOrigin]] = {}
    errors: dict[str, str] = {}
    wrapped: dict[str, tuple[int, str]] = {}
    bases: dict[str, str] = {}
    routes: dict[str, tuple[str, str]] = {}
    documents: set[str] = set()
    lists: dict[str, str] = {}
    types: dict[str, str] = {}
    project_error: str = ""
    configs: dict[str, tuple[str, bytes]] = {}


_UNWRAP = frozenset("parenthesized_expression non_null_expression as_expression satisfies_expression".split())
_NON_DOC_ARG = frozenset("object array string template_string function_expression arrow_function".split())
_DECL_NODE = frozenset(
    "function_declaration function_signature generator_function_declaration "
    "abstract_class_declaration class_declaration variable_declarator enum_declaration".split()
)


def expression_value(node: SgNode) -> SgNode:
    while node.kind() in _UNWRAP:
        child = next((c for c in node.children() if c.is_named() and c.kind() != "comment"), None)
        if not child:
            break
        node = child
    return node


def bind_declaration(
    name: str, block: SgNode | None, repeated: bool, scopes: dict[str, dict[int, str]]
) -> tuple[str, str]:
    kind = "store" if name.endswith("Store") else "component" if name[0].isupper() else "symbol"
    schema = name.endswith("Schema")
    if kind == "symbol" and not name.startswith("use") and not schema:
        kind = "function"
    if block and (schema or kind == "function" and repeated):
        pos = block.range().start
        target = f"{name}_L{pos.line + 1}_C{pos.column + 1}" if repeated else name
        name = scopes.setdefault(name, {}).setdefault(pos.index, target)
    return kind, name


def exported_value(decl: SgNode, fn: SgNode) -> bool:
    parent = decl.parent()
    if not parent or parent.children()[0].kind() != "const":
        return False
    stmt = parent.parent()
    return bool(
        stmt
        and stmt.kind() in {"program", "export_statement"}
        and expression_value(fn).kind() in {"array", "object", "new_expression", "call_expression", "class"}
    )


def client_argument(node: SgNode) -> str:
    fn = node.field("function")
    if fn and re.fullmatch(
        r"(?:[\w$]+\.)?use(?:LazyQuery|SuspenseQuery|Query|Mutation|Subscription)", fn.text()
    ):
        args = arguments(node)
        if not args:
            return ""
        arg = expression_value(args[0])
        if arg.kind() == "identifier":
            return arg.text()
        # Object and function forms are common in HTTP query libraries.
        if arg.kind() not in _NON_DOC_ARG:
            return "?"
    return ""


def gql_literal(node: SgNode) -> SgNode | None:
    if (tag := node.field("function")) and tag.text() == "gql":
        args = node.field("arguments")
        if args and args.kind() == "template_string":
            return args
        items = arguments(node)
        if len(items) == 1 and items[0].kind() in {"template_string", "string"}:
            return items[0]
    return None


def lazy_import(node: SgNode) -> str:
    for _ in range(2):
        fn = node.field("function")
        args = arguments(node)
        if not fn or fn.kind() not in ("identifier", "member_expression") or len(args) != 1:
            break
        node = args[0]
        if fn.text() in ("lazy", "React.lazy") and node.kind() == "arrow_function":
            body = node.field("body")
            if body and (match := LITERAL_IMPORT.fullmatch(body.text())):
                return match[1]
            break
    return ""


def names(pattern: SgNode) -> Iterator[str]:
    if pattern.kind() in {"identifier", "shorthand_property_identifier_pattern"}:
        yield pattern.text()
    elif pattern.kind() in {"object_pattern", "array_pattern"}:
        for child in pattern.children():
            if child.is_named() and child.kind() != "comment":
                yield from names(child)
    elif pattern.kind() in {
        "pair_pattern",
        "object_assignment_pattern",
        "assignment_pattern",
        "rest_pattern",
    }:
        if children := [c for c in pattern.children() if c.is_named()]:
            yield from names(children[-1] if pattern.kind() == "pair_pattern" else children[0])


def base_path(value: SgNode) -> str:
    if value.kind() not in {"string", "template_string"}:
        return ""
    text = value.text()[1:-1]
    match = re.fullmatch(r"(?:\$\{\w+\})?(/[A-Za-z][\w/-]{0,64})", text)
    return match[1].rstrip("/") if match and not PRIVATE.search(text) else ""


def wrapped_default(node: SgNode) -> tuple[str, str] | None:
    wrapper = ""
    for _ in range(4):
        fn = node.field("function")
        args = arguments(node)
        if (
            not fn
            or not re.fullmatch(r"with[A-Z]\w*|(?:React\.)?memo|observer", fn.text())
            or not args
            or any(a.kind() not in ("string", "number", "true", "false", "null") for a in args[1:])
        ):
            break
        # A transparent outer wrapper cannot verify an inner permission check.
        if not wrapper or fn.text().startswith("with"):
            wrapper = fn.text()
        node = args[0]
        if node.kind() == "identifier" and node.text()[:1].isupper():
            return wrapper, node.text()
        if node.kind() != "call_expression":
            break
    return None


def _imports(info: Module, stmt: SgNode, source: str) -> None:
    src = stmt.field("source")
    kids = stmt.children()
    if not src:
        return
    type_only = bool(_TYPE_ONLY.match(source, kids[0].range().start.index))
    module = src.text()[1:-1]
    for spec in stmt.find_all(kind="import_specifier"):
        if key := spec.field("name"):
            names = info.type_imports if type_only or spec.text().startswith("type ") else info.imports
            names[(spec.field("alias") or key).text()] = (module, key.text())
    if type_only:
        return
    for clause in kids:
        if clause.kind() != "import_clause":
            continue
        for child in clause.children():
            if child.kind() == "identifier":
                info.imports[child.text()] = (module, "default")
            if child.kind() == "namespace_import":
                info.imports[child.children()[-1].text()] = (module, "*")


def _class_fields(info: Module, d: SgNode, name: str) -> None:
    for field in (d.field("body") or d).children():
        if (
            field.kind() == "public_field_definition"
            and (key := field.field("name"))
            and key.text().lower() == "baseurl"
            and (init := field.field("value"))
        ):
            info.fields.setdefault(name, {})[key.text()] = (
                init.text() if init.kind() == "identifier" else base_path(init)
            )


class _Declarations(msgspec.Struct):
    info: Module
    locals: list[str] = []
    classes: set[str] = set()
    instance: str = ""
    defaults: int = 0

    def _binding(self, d: SgNode, name: str, decl: SgNode) -> None:
        info = self.info
        if d.kind() != "function_signature":
            self.locals.append(name)
        value = d.field("value")
        if value and decl.children()[0].kind() == "const" and (base := base_path(value)):
            info.bases[name] = base
        if name[:1].isupper() and (wrapper := forwarding_route(value or d)):
            info.routes[name] = wrapper
        if (
            d.kind() in {"function_declaration", "class_declaration"}
            or value
            and value.kind() in {"arrow_function", "function_expression"}
            or name[:1].isupper()
        ):
            info.declarations = True
        if value and value.kind() == "call_expression":
            if mod := lazy_import(value):
                info.lazy[name] = mod
            if gql_literal(value):
                info.documents.add(name)
        if name.startswith("use"):
            docs = {doc for call in d.find_all(kind="call_expression") if (doc := client_argument(call))}
            if len(docs) == 1 and "?" not in docs:
                info.hooks[name] = docs.pop()

    def declaration(self, decl: SgNode, *, exported: bool = False, default: bool = False) -> None:
        info = self.info
        if decl.kind() in ("expression_statement", "ERROR") and re.search(r"\bexports\b", decl.text()):
            info.incomplete = True
        for d in (
            decl.children() if decl.kind() in ("lexical_declaration", "variable_declaration") else [decl]
        ):
            ident = d.field("name")
            if ident and ident.kind() in ("object_pattern", "array_pattern"):
                if exported:
                    info.exports.update((name, ("", name)) for name in names(ident))
                continue
            if not ident or d.kind() not in _DECL_NODE:
                if default:
                    info.unknown_default = True
                elif exported and d.is_named() and d.kind() != "comment":
                    info.incomplete = True
                continue
            name = ident.text()
            if d.kind() == "class_declaration":
                self.classes.add(name)
                _class_fields(info, d, name)
            if exported:
                info.exports["default" if default else name] = ("", name)
            self._binding(d, name, decl)

    def default_value(self, value: SgNode) -> None:
        info = self.info
        if value.kind() == "identifier":
            info.exports["default"] = ("", value.text())
        elif value.kind() == "new_expression":
            constructor = value.field("constructor")
            if constructor and constructor.kind() == "identifier" and not value.find(kind="ERROR"):
                self.instance = constructor.text()
            info.unsupported_instance = True
        elif value.kind() == "call_expression" and (wrapped := wrapped_default(value)):
            info.wrapped = value.range().start.line + 1
            info.wrapper, component = wrapped
            info.exports["default"] = ("", component)
        else:
            info.unknown_default = True

    def export_names(self, stmt: SgNode, module: str, *, type_only: bool = False) -> None:
        for spec in stmt.find_all(kind="export_specifier"):
            key = spec.field("name")
            alias = spec.field("alias") or key
            if not alias:
                continue
            if type_only or key and spec.text().startswith("type "):
                self.info.types.add(alias.text())
            elif key:
                self.defaults += int(alias.text() == "default")
                self.info.exports[alias.text()] = module, key.text()

    def export(self, stmt: SgNode, source: str) -> None:
        info = self.info
        kids = stmt.children()
        start = kids[0].range().start.index
        # A TSX parse error inside a function body does not invalidate sibling exports.
        if any(c.kind() == "ERROR" or c.kind() == "export_clause" and c.find(kind="ERROR") for c in kids):
            info.incomplete = True
        decl = stmt.field("declaration")
        if _TYPE_ONLY.match(source, start):
            if decl and (type_name := decl.field("name")):
                info.types.add(type_name.text())
            self.export_names(stmt, "", type_only=True)
            return
        default = any(c.kind() == "default" for c in kids)
        if _EXPORT_EQUALS.match(source, start):
            info.incomplete = True
        self.defaults += int(default)
        if ns := stmt.find(kind="namespace_export"):
            info.uncertain.add(ns.children()[-1].text())
            return
        src = stmt.field("source")
        module = src.text()[1:-1] if src else ""
        if src and any(c.kind() == "*" for c in kids):
            info.stars.append(module)
        self.export_names(stmt, module)
        if value := stmt.field("value"):
            self.default_value(value)
        if decl:
            self.declaration(decl, exported=True, default=default)

    def finish(self) -> Module:
        info = self.info
        if (
            self.instance in self.classes
            and self.defaults == 1
            and self.locals.count(self.instance) == 1
            and self.instance not in info.imports
            and not info.incomplete
        ):
            # Preserve the distinction from a named import of the constructor through re-exports.
            info.exports["default"] = ("", "new " + self.instance)
            info.unsupported_instance = False
        if self.defaults > 1 or info.wrapped and self.locals.count(info.exports["default"][1]) != 1:
            info.unknown_default = True
        return info


def describe_root(root: SgNode, source: str) -> Module:
    """Summarize imports, exports, hooks, and wrappers from an already-parsed AST root."""
    info = Module()
    if "import(" in source:
        info.dynamic = [
            match[1]
            for keyword in root.find_all(kind="import")
            if (call := keyword.parent()) and (match := LITERAL_IMPORT.fullmatch(call.text()))
        ]
    declarations = _Declarations(info)
    for stmt in root.children():
        if stmt.kind() == "import_statement":
            _imports(info, stmt, source)
        elif stmt.kind() == "export_statement":
            declarations.export(stmt, source)
        else:
            if stmt.kind() == "ERROR" and re.search(r"\bexport\b", stmt.text()):
                info.incomplete = True
            declarations.declaration(stmt)
    values = _values.read(root)
    info.lists, info.valued = values.lists, set(values.lines)
    return declarations.finish()
