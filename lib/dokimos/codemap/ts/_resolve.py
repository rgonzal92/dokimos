"""Resolve JS/TS exports and bind each import to its definition."""

import posixpath as pp
from collections.abc import Callable

from dokimos.codemap.ts._modules import Bindings, Module, dynamic_name
from dokimos.codemap.ts._projects import Projects
from dokimos.core.models import AliasOrigin

type _Target = tuple[str, str, int]
type _FollowResult = tuple[frozenset[_Target], tuple[AliasOrigin, ...]]
type _Seen = dict[tuple[str, str], set[_Target] | None]


class Resolver:
    def __init__(self, projects: Projects, module: Callable[[str], Module]):
        self.projects = projects
        self.module = module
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

    def _exporting_module(self, path: str, name: str) -> Module:
        try:
            info = self.module(path)
        except KeyError as exc:
            raise ValueError("unknown") from exc
        if name == "default" and info.unsupported_instance:
            raise ValueError("constructed default export unsupported")
        if name in info.uncertain or info.incomplete and name not in info.exports:
            raise ValueError("unknown")
        if name == "default" and info.unknown_default:
            raise ValueError("unknown")
        return info

    def follow(
        self, path: str, name: str, seen: _Seen, origins: list[AliasOrigin], depth: int = 0
    ) -> set[_Target]:
        def reexports(next_steps: list[tuple[str, str]]) -> set[_Target]:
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
            return runtime or set(sorted(results)[:1])

        if depth > 8 or len(seen) >= 64:
            raise ValueError("export limit")
        if (path, name) in seen:
            prior = seen[path, name]
            if prior is None:
                raise ValueError("export cycle")
            return prior
        seen[path, name] = None
        info = self._exporting_module(path, name)
        if name in info.exports:
            module, key = info.exports[name]
            if not module and key in info.imports:
                module, key = info.imports[key]
            if module:
                results = reexports([(module, key)])
            else:
                results = {(path, key, info.wrapped if name == "default" else 0)}
        elif name in info.types:
            # A type can satisfy an import without creating a runtime edge.
            results = {(path, "*", 0)}
        elif name == "default":
            results = set()
        else:
            results = reexports([(module, name) for module in info.stars])
        seen[path, name] = results
        return results

    def definition(self, path: str, name: str) -> tuple[str, str] | None:
        owner = self.module(path)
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

    def valued_type(self, path: str, name: str, depth: int = 0) -> tuple[str, str] | None:
        """Where a type with fixed values is declared, following imports and barrels."""
        try:
            info = self.module(path)
        except KeyError:
            return None
        if name in info.valued:
            return path, name
        module, key = info.exports.get(name, ("", name))
        steps = [(module, key)] if module else []
        if not module and key in (known := info.imports | info.type_imports):
            steps = [known[key]]
        for module, key in steps or [(star, name) for star in info.stars]:
            dest, _, _ = self.projects.resolve(path, module, self.projects.owner(path))
            if dest and depth < 8 and (found := self.valued_type(dest, key, depth + 1)):
                return found
        return None

    def hook_document(self, path: str, name: str) -> tuple[str, str] | None:
        doc = self.module(path).hooks.get(name)
        if doc and (target := self.definition(path, doc)):
            file, var = target
            if var in self.module(file).documents:
                return target
        return None

    def base(self, path: str, name: str) -> str:
        if name.startswith("/"):
            return name
        if target := self.definition(path, name):
            file, var = target
            return self.module(file).bases.get(var, "")
        return ""

    def bind(self, path: str) -> Bindings:
        info = self.module(path)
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

        def bind_target(origin: AliasOrigin, alias: bool, raw: str, dest: str, target: _Target) -> str:
            file, actual, line = target
            handle, module = origin.handle, origin.module
            owner = self.module(file)
            if (
                file == dest
                and actual == origin.key
                and module.startswith(".")
                and module not in ("./", ".", "..")
                and not module.endswith("/")
                and not pp.splitext(module)[1]
            ):
                ref = raw
            else:
                ref = relative(file, actual)
            if actual.startswith("new "):
                for field, variable in owner.fields.get(actual[4:], {}).items():
                    if base := self.base(file, variable):
                        result.bases[handle + "." + field] = base
            if actual in owner.routes:
                result.routes[handle] = owner.routes[actual]
            if actual in owner.lists:
                result.lists[handle] = owner.lists[actual]
            if line:
                result.wrapped[handle] = line, owner.wrapper
            if alias:
                result.aliases.setdefault(ref, []).append(origin)
            if doc := self.hook_document(file, actual):
                result.operations[handle] = relative(*doc)
            return ref

        def resolve(module: str, key: str, handle: str) -> str:
            origin = AliasOrigin(path, module, key, handle)
            dest, error, alias = self.projects.resolve(path, module, opts, result.configs, origin)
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
                        return bind_target(origin, alias, raw, dest, next(iter(targets)))
                    target = self.module(dest)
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
        for handle in {**info.imports, **info.type_imports}:
            if (declared := self.valued_type(path, handle)) and declared[0] != path:
                result.types[handle] = relative(*declared)
        for handle, module in info.lazy.items():
            result.lazy[handle] = resolve(module, "default", handle)
        for module in sorted(set(info.dynamic).difference(info.lazy.values())):
            result.dynamic[module] = resolve(module, "*", dynamic_name(module))
        for name, doc in info.hooks.items():
            if doc in info.imports or doc in info.documents:
                result.operations[name] = result.imports.get(doc, relative(path, doc))
        return result
