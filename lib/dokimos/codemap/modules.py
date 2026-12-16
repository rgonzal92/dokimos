"""Small, cached module interfaces. Only literal, in-root bindings are followed."""

import posixpath as pp
import re

import msgspec
from ast_grep_py import SgNode, SgRoot

from dokimos.codemap.behavior import arguments
from dokimos.codemap.projects import Projects


class Module(msgspec.Struct, omit_defaults=True):
    imports: dict[str, tuple[str, str]] = {}
    exports: dict[str, tuple[str, str]] = {}
    stars: list[str] = []
    wrapped: str = ""
    incomplete: bool = False
    hooks: dict[str, str] = {}
    documents: set[str] = set()
    lazy: dict[str, str] = {}
    signature: str = ""


class Bindings(msgspec.Struct, omit_defaults=True):
    imports: dict[str, str] = {}
    operations: dict[str, str] = {}
    lazy: dict[str, str] = {}
    aliases: dict[str, list[str]] = {}
    errors: dict[str, str] = {}
    wrapped: str = ""
    documents: set[str] = set()
    project_error: str = ""


def client_argument(node: SgNode) -> str:
    fn = node.field("function")
    if fn and re.fullmatch(
        r"(?:[\w$]+\.)?use(?:LazyQuery|SuspenseQuery|Query|Mutation|Subscription)", fn.text()
    ):
        args = arguments(node)
        if args and args[0].kind() == "identifier":
            return args[0].text()
    return ""


def lazy_import(node: SgNode) -> str:
    for _ in range(2):
        fn = node.field("function")
        args = arguments(node)
        if not fn or fn.kind() not in ("identifier", "member_expression") or len(args) != 1:
            break
        node = args[0]
        if fn.text() in ("lazy", "React.lazy") and node.kind() == "arrow_function":
            body = node.field("body")
            if body and (match := re.fullmatch(r"""import\(\s*['"]([^'"]+)['"]\s*\)""", body.text())):
                return match[1]
            break
    return ""


def describe(source: str) -> Module:
    root = SgRoot(source, "tsx").root()
    info = Module()
    for stmt in root.children():
        decl = stmt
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
            if re.match(r"export\s+type\b", stmt.text()):
                continue
            default = any(c.kind() == "default" for c in stmt.children())
            src = stmt.field("source")
            if src and any(c.kind() == "*" for c in stmt.children()):
                info.stars.append(src.text()[1:-1])
            for spec in stmt.find_all(kind="export_specifier"):
                key = spec.field("name")
                if key and not spec.text().startswith("type "):
                    info.exports[(spec.field("alias") or key).text()] = (
                        src.text()[1:-1] if src else "",
                        key.text(),
                    )
            if value := stmt.field("value"):
                if value.kind() == "identifier":
                    info.exports["default"] = ("", value.text())
                elif value.kind() == "call_expression":
                    args = arguments(value)
                    fn = value.field("function")
                    if (
                        fn
                        and re.fullmatch(r"with[A-Z]\w*", fn.text())
                        and args
                        and args[0].kind() == "identifier"
                        and args[0].text()[:1].isupper()
                        and all(a.kind() in ("string", "number", "true", "false", "null") for a in args[1:])
                    ):
                        info.wrapped = args[0].text()
                        info.exports["default"] = ("", info.wrapped)
                    else:
                        info.incomplete = True
                else:
                    info.incomplete = True
            if not (decl_node := stmt.field("declaration")):
                continue
            decl = decl_node
        if decl.kind() in ("expression_statement", "ERROR") and "export" in decl.text():
            info.incomplete = True
        for d in (
            decl.children() if decl.kind() in ("lexical_declaration", "variable_declaration") else [decl]
        ):
            ident = d.field("name")
            if not ident or d.kind() not in (
                "function_declaration",
                "class_declaration",
                "variable_declarator",
                "enum_declaration",
            ):
                if d.is_named() and (
                    default or (ident and ident.kind() in ("object_pattern", "array_pattern"))
                ):
                    info.incomplete = True
                continue
            name = ident.text()
            if exported:
                info.exports["default" if default else name] = ("", name)
            value = d.field("value")
            if value and value.kind() == "call_expression":
                if mod := lazy_import(value):
                    info.lazy[name] = mod
                if (tag := value.field("function")) and tag.text() == "gql":
                    info.documents.add(name)
            if name.startswith("use"):
                docs = {doc for call in d.find_all(kind="call_expression") if (doc := client_argument(call))}
                if len(docs) == 1:
                    info.hooks[name] = docs.pop()
    return info


class Resolver:
    def __init__(self, projects: Projects, modules: dict[str, Module]):
        self.projects = projects
        self.modules = modules

    def follow(
        self, path: str, name: str, seen: dict[tuple[str, str], set[tuple[str, str]] | None], depth: int = 0
    ) -> set[tuple[str, str]]:
        if depth > 8 or len(seen) >= 64:
            raise ValueError("export limit")
        if (path, name) in seen:
            prior = seen[path, name]
            if prior is None:
                raise ValueError("export cycle")
            return prior
        seen[path, name] = None
        info = self.modules.get(path)
        if not info or info.incomplete and name not in info.exports:
            raise ValueError("unknown")
        if name in info.exports:
            module, key = info.exports[name]
            if not module:
                if key in info.imports:
                    raise ValueError("unknown")
                seen[path, name] = {(path, key)}
                return {(path, key)}
            next_steps = [(module, key)]
        elif name == "default":
            return set()
        else:
            next_steps = [(m, name) for m in info.stars]
        results = set()
        for module, key in next_steps:
            dest, error, _ = self.projects.resolve(path, module, self.projects.owner(path))
            if not dest:
                raise ValueError(error or "external re-export")
            results.update(self.follow(dest, key, seen, depth + 1))
        seen[path, name] = results
        return results

    def bind(self, path: str) -> Bindings:
        info = self.modules[path]
        opts = self.projects.owner(path)
        result = Bindings(wrapped=info.wrapped, documents=info.documents, project_error=opts.error)

        def relative(dest: str, key: str) -> str:
            return "./" + pp.relpath(dest, pp.dirname(path) or ".") + "#" + key

        def resolve(module: str, key: str, handle: str) -> str:
            dest, error, alias = self.projects.resolve(path, module, opts)
            origin = module + "#" + key + ":" + handle
            raw = module + "#" + (handle if key in ("default", "*") else key)
            if not dest and not alias and not module.startswith(".") and not error:
                return raw
            if dest and key == "*":
                return relative(dest, "*")
            if dest:
                try:
                    targets = self.follow(dest, key, {})
                except ValueError as exc:
                    error = str(exc)
                else:
                    if len(targets) == 1:
                        file, actual = targets.pop()
                        ref = raw if not alias and file == dest and actual == key else relative(file, actual)
                        if alias:
                            result.aliases.setdefault(ref, []).append(origin)
                        if hook := self.modules[file].hooks.get(actual):
                            result.operations[handle] = relative(file, hook)
                        return ref
                    error = "multiple candidates" if targets else "no matching export"
            if alias:
                result.aliases.setdefault(raw, []).append(origin)
            result.errors[raw] = error or "unknown"
            return raw

        for handle, (module, key) in info.imports.items():
            result.imports[handle] = resolve(module, key, handle)
        for handle, module in info.lazy.items():
            result.lazy[handle] = resolve(module, "default", handle)
        for name, doc in info.hooks.items():
            result.operations[name] = result.imports.get(doc, relative(path, doc))
        return result
