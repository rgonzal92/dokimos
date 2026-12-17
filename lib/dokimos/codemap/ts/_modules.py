"""Internal JS/TS module summaries and cross-file export binding resolution."""

import posixpath as pp
import re
from collections.abc import Iterator, Mapping

import msgspec
from ast_grep_py import SgNode

from dokimos.codemap.ts._behavior import arguments, forwarding_route
from dokimos.codemap.ts._projects import Projects
from dokimos.core.models import AliasOrigin
from dokimos.core.sanitize import PRIVATE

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
    lazy: dict[str, str] = {}
    dynamic: list[str] = []
    signature: str = ""
    aliases: dict[str, list[AliasOrigin]] = {}
    errors: dict[str, str] = {}

    def local_exports(self) -> set[str]:
        return {key for module, key in self.exports.values() if not module and key not in self.imports}

    def same_interface(self, other: "Module") -> bool:
        return (
            self.imports == other.imports
            and self.exports == other.exports
            and self.stars == other.stars
            and self.wrapped == other.wrapped
            and self.wrapper == other.wrapper
            and self.unknown_default == other.unknown_default
            and self.unsupported_instance == other.unsupported_instance
            and self.fields == other.fields
            and self.types == other.types
            and self.uncertain == other.uncertain
            and self.declarations == other.declarations
            and self.incomplete == other.incomplete
            and self.hooks == other.hooks
            and self.bases == other.bases
            and self.routes == other.routes
            and self.documents == other.documents
            and self.lazy == other.lazy
            and self.dynamic == other.dynamic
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
    project_error: str = ""


_UNWRAP = frozenset("parenthesized_expression non_null_expression as_expression satisfies_expression".split())
_NON_DOC_ARG = frozenset("object array string template_string function_expression arrow_function".split())
_DECL_NODE = frozenset(
    "function_declaration function_signature generator_function_declaration "
    "abstract_class_declaration class_declaration variable_declarator enum_declaration".split()
)
type _FollowResult = tuple[frozenset[tuple[str, str, int]], tuple[AliasOrigin, ...]]


def expression_value(node: SgNode) -> SgNode:
    while node.kind() in _UNWRAP:
        child = next((c for c in node.children() if c.is_named() and c.kind() != "comment"), None)
        if not child:
            break
        node = child
    return node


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


def describe_root(root: SgNode, source: str) -> Module:
    """Summarize imports, exports, hooks, and wrappers from an already-parsed AST root."""
    info = Module()
    if "import(" in source:
        info.dynamic = [
            match[1]
            for keyword in root.find_all(kind="import")
            if (call := keyword.parent()) and (match := LITERAL_IMPORT.fullmatch(call.text()))
        ]
    locals_: list[str] = []
    classes: set[str] = set()
    instance = ""
    defaults = 0
    for stmt in root.children():
        decl = stmt
        if stmt.kind() == "ERROR" and re.search(r"\bexport\b", stmt.text()):
            info.incomplete = True
        if stmt.kind() == "import_statement":
            src = stmt.field("source")
            if not src or re.match(r"import\s+type\b", stmt.text()):
                continue
            module = src.text()[1:-1]
            for spec in stmt.find_all(kind="import_specifier"):
                key = spec.field("name")
                if key and not spec.text().startswith("type "):
                    info.imports[(spec.field("alias") or key).text()] = (module, key.text())
            for clause in stmt.children():
                if clause.kind() != "import_clause":
                    continue
                for child in clause.children():
                    if child.kind() == "identifier":
                        info.imports[child.text()] = (module, "default")
                    if child.kind() == "namespace_import":
                        info.imports[child.children()[-1].text()] = (module, "*")
            continue
        exported = stmt.kind() == "export_statement"
        default = False
        if exported:
            # A TSX parse error inside a function body does not invalidate sibling exports.
            if any(
                child.kind() == "ERROR" or child.kind() == "export_clause" and child.find(kind="ERROR")
                for child in stmt.children()
            ):
                info.incomplete = True
            if re.match(r"export\s+(?:type|interface)\b", stmt.text()):
                if declaration := stmt.field("declaration"):
                    if type_name := declaration.field("name"):
                        info.types.add(type_name.text())
                for spec in stmt.find_all(kind="export_specifier"):
                    if type_name := spec.field("alias") or spec.field("name"):
                        info.types.add(type_name.text())
                continue
            default = any(c.kind() == "default" for c in stmt.children())
            if re.match(r"export\s*=", stmt.text()):
                info.incomplete = True
            defaults += int(default)
            src = stmt.field("source")
            if ns := stmt.find(kind="namespace_export"):
                info.uncertain.add(ns.children()[-1].text())
                continue
            if src and any(c.kind() == "*" for c in stmt.children()):
                info.stars.append(src.text()[1:-1])
            for spec in stmt.find_all(kind="export_specifier"):
                key = spec.field("name")
                if key and spec.text().startswith("type "):
                    info.types.add((spec.field("alias") or key).text())
                elif key:
                    defaults += int((spec.field("alias") or key).text() == "default")
                    info.exports[(spec.field("alias") or key).text()] = (
                        src.text()[1:-1] if src else "",
                        key.text(),
                    )
            if value := stmt.field("value"):
                if value.kind() == "identifier":
                    info.exports["default"] = ("", value.text())
                elif value.kind() == "new_expression":
                    constructor = value.field("constructor")
                    if constructor and constructor.kind() == "identifier" and not value.find(kind="ERROR"):
                        instance = constructor.text()
                    info.unsupported_instance = True
                elif value.kind() == "call_expression":
                    if wrapped := wrapped_default(value):
                        info.wrapped = value.range().start.line + 1
                        info.wrapper, component = wrapped
                        info.exports["default"] = ("", component)
                    else:
                        info.unknown_default = True
                else:
                    info.unknown_default = True
            if not (decl_node := stmt.field("declaration")):
                continue
            decl = decl_node
        if decl.kind() in ("expression_statement", "ERROR") and re.search(r"\bexports\b", decl.text()):
            info.incomplete = True
        for d in (
            decl.children() if decl.kind() in ("lexical_declaration", "variable_declaration") else [decl]
        ):
            ident = d.field("name")
            if ident and ident.kind() in ("object_pattern", "array_pattern"):
                if exported:
                    for export in names(ident):
                        info.exports[export] = ("", export)
                continue
            if not ident or d.kind() not in _DECL_NODE:
                if default:
                    info.unknown_default = True
                elif exported and d.is_named() and d.kind() != "comment":
                    info.incomplete = True
                continue
            name = ident.text()
            if d.kind() == "class_declaration":
                classes.add(name)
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
            if d.kind() != "function_signature":
                locals_.append(name)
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
            if exported:
                info.exports["default" if default else name] = ("", name)
            if value and value.kind() == "call_expression":
                if mod := lazy_import(value):
                    info.lazy[name] = mod
                if gql_literal(value):
                    info.documents.add(name)
            if name.startswith("use"):
                docs = {doc for call in d.find_all(kind="call_expression") if (doc := client_argument(call))}
                if len(docs) == 1 and "?" not in docs:
                    info.hooks[name] = docs.pop()
    if (
        instance in classes
        and defaults == 1
        and locals_.count(instance) == 1
        and instance not in info.imports
        and not info.incomplete
    ):
        # Preserve the distinction from a named import of the constructor through re-exports.
        info.exports["default"] = ("", "new " + instance)
        info.unsupported_instance = False
    if defaults > 1 or info.wrapped and locals_.count(info.exports["default"][1]) != 1:
        info.unknown_default = True
    return info


class Resolver:
    def __init__(self, projects: Projects, modules: Mapping[str, Module]):
        self.projects = projects
        self.modules = modules
        self._follow_cache: dict[tuple[str, str], _FollowResult | ValueError] = {}

    def _follow_top(self, dest: str, key: str) -> _FollowResult:
        if (cached := self._follow_cache.get((dest, key))) is not None:
            if isinstance(cached, ValueError):
                raise cached
            return cached
        origins: list[AliasOrigin] = []
        try:
            result = (frozenset(self.follow(dest, key, {}, origins)), tuple(origins))
        except ValueError as exc:
            self._follow_cache[dest, key] = exc
            raise
        self._follow_cache[dest, key] = result
        return result

    def follow(
        self,
        path: str,
        name: str,
        seen: dict[tuple[str, str], set[tuple[str, str, int]] | None],
        origins: list[AliasOrigin],
        depth: int = 0,
    ) -> set[tuple[str, str, int]]:
        if depth > 8 or len(seen) >= 64:
            raise ValueError("export limit")
        if (path, name) in seen:
            prior = seen[path, name]
            if prior is None:
                raise ValueError("export cycle")
            return prior
        seen[path, name] = None
        info = self.modules.get(path)
        if info and name == "default" and info.unsupported_instance:
            raise ValueError("constructed default export unsupported")
        if not info or name in info.uncertain or info.incomplete and name not in info.exports:
            raise ValueError("unknown")
        if name == "default" and info.unknown_default:
            raise ValueError("unknown")
        if name in info.exports:
            module, key = info.exports[name]
            if not module and key in info.imports:
                module, key = info.imports[key]
            if not module:
                target = {(path, key, info.wrapped if name == "default" else 0)}
                seen[path, name] = target
                return target
            next_steps = [(module, key)]
        elif name in info.types:
            # A type can satisfy an import but must never supply a runtime edge.
            typed = {(path, "*", 0)}
            seen[path, name] = typed
            return typed
        elif name == "default":
            seen[path, name] = set()
            return set()
        else:
            next_steps = [(m, name) for m in info.stars]
        results = set()
        for module, key in next_steps:
            dest, error, alias = self.projects.resolve(path, module, self.projects.owner(path))
            try:
                if not dest:
                    raise ValueError(error or "external re-export")
                matches = self.follow(dest, key, seen, origins, depth + 1)
                if alias:
                    origins.append(AliasOrigin(path, module, key, name))
                results.update(matches)
            except ValueError as exc:
                if alias and not exc.args[1:]:
                    raise ValueError(exc.args[0], AliasOrigin(path, module, key, name)) from exc
                raise
        runtime = {item for item in results if item[1] != "*"}
        results = runtime or set(sorted(results)[:1])
        seen[path, name] = results
        return results

    def definition(self, path: str, name: str) -> tuple[str, str] | None:
        owner = self.modules[path]
        if name not in owner.imports:
            return path, name
        spec, key = owner.imports[name]
        dest, _, _ = self.projects.resolve(path, spec, self.projects.owner(path))
        if not dest:
            return None
        try:
            matches, _ = self._follow_top(dest, key)
        except ValueError:
            return None
        if len(matches) != 1:
            return None
        file, var, _ = next(iter(matches))
        return file, var

    def hook_document(self, path: str, name: str) -> tuple[str, str] | None:
        doc = self.modules[path].hooks.get(name)
        if doc and (target := self.definition(path, doc)):
            file, var = target
            if var in self.modules[file].documents:
                return target
        return None

    def base(self, path: str, name: str) -> str:
        if name.startswith("/"):
            return name
        if target := self.definition(path, name):
            file, var = target
            return self.modules[file].bases.get(var, "")
        return ""

    def bind(self, path: str) -> Bindings:
        info = self.modules[path]
        opts = self.projects.owner(path)
        result = Bindings(
            exports=info.local_exports(),
            routes=info.routes.copy(),
            documents=info.documents,
            project_error=opts.error,
        )

        folder = pp.dirname(path) or "."

        def relative(dest: str, key: str) -> str:
            return "./" + pp.relpath(dest, folder) + "#" + key

        def resolve(module: str, key: str, handle: str) -> str:
            dest, error, alias = self.projects.resolve(path, module, opts)
            origin = AliasOrigin(path, module, key, handle)
            raw = module + "#" + (handle if key in ("default", "*") else key)
            if not dest and not alias and not module.startswith(".") and not error:
                return raw
            if dest and key == "*":
                return relative(dest, "*")
            if dest:
                try:
                    targets, origins = self._follow_top(dest, key)
                except ValueError as exc:
                    error = exc.args[0]
                    if len(exc.args) > 1:
                        alias, origin = True, exc.args[1]
                else:
                    if len(targets) == 1:
                        file, actual, line = next(iter(targets))
                        if (
                            file == dest
                            and actual == key
                            and module.startswith(".")
                            and module not in ("./", ".", "..")
                            and not module.endswith("/")
                            and not pp.splitext(module)[1]
                        ):
                            ref = raw
                        else:
                            ref = relative(file, actual)
                        if actual.startswith("new "):
                            for field, variable in self.modules[file].fields.get(actual[4:], {}).items():
                                if base := self.base(file, variable):
                                    result.bases[handle + "." + field] = base
                        if actual in self.modules[file].routes:
                            result.routes[handle] = self.modules[file].routes[actual]
                        if line:
                            result.wrapped[handle] = line, self.modules[file].wrapper
                        if alias:
                            result.aliases.setdefault(ref, []).append(origin)
                        if doc := self.hook_document(file, actual):
                            result.operations[handle] = relative(*doc)
                        return ref
                    target = self.modules[dest]
                    if origins:
                        result.aliases.setdefault(raw, []).extend(origins)
                        alias = False
                    error = (
                        "multiple candidates"
                        if targets
                        else "no matching export"
                        if target.exports or target.stars or target.declarations or target.uncertain
                        else "no indexed definitions"
                    )
            if alias:
                result.aliases.setdefault(raw, []).append(origin)
            result.errors[raw] = error or "unknown"
            return raw

        for handle, (module, key) in info.imports.items():
            result.imports[handle] = resolve(module, key, handle)
        for handle, module in info.lazy.items():
            result.lazy[handle] = resolve(module, "default", handle)
        # Recheck literal dynamic imports against the current asset inventory even on reuse.
        for module in sorted(set(info.dynamic).difference(info.lazy.values())):
            result.dynamic[module] = resolve(module, "*", dynamic_name(module))
        for name, doc in info.hooks.items():
            if doc in info.imports or doc in info.documents:
                result.operations[name] = result.imports.get(doc, relative(path, doc))
        return result
