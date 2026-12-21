"""Deep in-process JS/TS Source Map analyzer. Parses each changed file once."""

from collections.abc import Callable, Iterable, Iterator, Mapping
from hashlib import sha256

import msgspec
from ast_grep_py import SgNode, SgRoot

from dokimos.codemap.ts import _frames
from dokimos.codemap.ts._extract import extract_root
from dokimos.codemap.ts._modules import Bindings, Module, Resolver, describe_root
from dokimos.codemap.ts._projects import Projects, config_file
from dokimos.core.models import AliasOrigin, Symbol

__all__ = [
    "Module",
    "Projects",
    "config_file",
    "describe_root",
    "RepoExtraction",
    "analyze_repo",
    "extract_source",
]


class RepoExtraction(msgspec.Struct):
    symbols: dict[str, list[Symbol]]
    reused: set[str]
    interfaces: dict[str, Module]
    aliases: dict[str, dict[str, list[AliasOrigin]]]
    errors: dict[str, dict[str, str]]
    updated: set[str] = set()
    limitations: dict[str, tuple[str, bool]] = {}


class _ModuleView(Mapping[str, Module]):
    """Lazy view over unchanged cached modules plus freshly parsed changed modules."""

    def __init__(self, paths: set[str], changed: Mapping[str, Module], cached: Mapping[str, Module]) -> None:
        self._paths = paths
        self._changed = changed
        self._cached = cached

    def __getitem__(self, key: str) -> Module:
        if key in self._changed:
            return self._changed[key]
        if key in self._paths:
            return self._cached[key]
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(self._paths)

    def __len__(self) -> int:
        return len(self._paths)

    def __contains__(self, key: object) -> bool:
        return key in self._paths


def _binding_signature(binding: Bindings) -> str:
    """Hash only the binding fields consumed by extract_root so warm sync matches cold sync."""
    parts = (
        binding.imports,
        binding.configs,
        binding.lazy,
        binding.dynamic,
        binding.operations,
        binding.project_error,
        # Only hook extraction consumes errors. All other failures are relinked by the store.
        sorted(
            ref for name, ref in binding.imports.items() if name.startswith("use") and ref in binding.errors
        ),
        binding.wrapped,
        binding.routes,
        binding.bases,
        sorted(binding.documents),
    )
    return sha256(msgspec.json.encode(parts)).hexdigest()


def extract_source(source: str) -> list[Symbol]:
    """Parse and extract one standalone JS/TS file in a single AST pass."""
    root = SgRoot(source, "tsx").root()
    return extract_root(root)


_MAX_AST_CACHE_BYTES = 256 * 1024


def analyze_repo(
    changed_sources: Mapping[str, str],
    unchanged_paths: Iterable[str],
    configs: dict[str, bytes],
    assets: set[str],
    cached_interfaces: Mapping[str, Module],
    read_source: Callable[[str], str],
    excluded: Callable[[str], bool] | None = None,
    *,
    same_env: bool = False,
) -> RepoExtraction:
    """Analyze one JS/TS repository in memory, reusing unchanged files when bindings hold."""
    changed_mods: dict[str, Module] = {}
    roots: dict[str, SgNode] = {}
    cached_bytes = 0
    interfaces_unchanged = same_env and len(changed_sources) > 0
    for path, source in changed_sources.items():
        root = SgRoot(source, "tsx").root()
        mod = describe_root(root, source)
        changed_mods[path] = mod
        if interfaces_unchanged:
            prior = cached_interfaces.get(path)
            if prior is None or not mod.same_interface(prior):
                interfaces_unchanged = False
        if cached_bytes + len(source) <= _MAX_AST_CACHE_BYTES:
            roots[path] = root
            cached_bytes += len(source)
    unchanged_list = list(unchanged_paths)
    all_paths = set(changed_mods) | set(unchanged_list)
    same_set = (
        same_env
        and len(all_paths) == len(cached_interfaces)
        and all(path in cached_interfaces for path in all_paths)
    )
    skip_unchanged_bind = same_set and (not changed_sources or interfaces_unchanged)

    symbols: dict[str, list[Symbol]] = {}
    reused: set[str] = set()
    aliases: dict[str, dict[str, list[AliasOrigin]]] = {}
    errors: dict[str, dict[str, str]] = {}
    updated: set[str] = set()

    result = RepoExtraction(symbols, reused, changed_mods, aliases, errors, updated)
    modules = changed_mods
    view: Mapping[str, Module]
    if skip_unchanged_bind:
        reused.update(unchanged_list)
        if not changed_sources:
            return result
        view = _ModuleView(all_paths, modules, cached_interfaces)
    else:
        preload = getattr(cached_interfaces, "preload", None)
        if callable(preload):
            preload()
        for path in unchanged_list:
            modules[path] = cached_interfaces[path]
        view = modules
    resolver = Resolver(Projects(configs, view, assets, excluded), view)
    for path, mod in modules.items():
        is_changed = path in changed_sources
        prev_aliases, prev_errors, prev_sig = mod.aliases, mod.errors, mod.signature
        binding = resolver.bind(path)
        aliases[path] = mod.aliases = binding.aliases
        errors[path] = mod.errors = binding.errors
        digest = _binding_signature(binding)
        parsed = roots.pop(path, None)
        if not is_changed and digest == prev_sig:
            reused.add(path)
            if mod.aliases != prev_aliases or mod.errors != prev_errors:
                updated.add(path)
            continue
        mod.signature = digest
        if parsed is None:
            parsed = SgRoot(changed_sources[path] if is_changed else read_source(path), "tsx").root()
        result.limitations[path] = binding.project_error, bool(parsed.find(kind="ERROR"))
        symbols[path] = _frames.annotate(extract_root(parsed, binding), parsed, binding, path)
    return result
