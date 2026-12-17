"""Deep in-process JS/TS Source Map analyzer. Parses each changed file once."""

from collections.abc import Callable, Iterable, Mapping
from hashlib import sha256

import msgspec
from ast_grep_py import SgNode, SgRoot

from dokimos.codemap.ts._extract import extract_root
from dokimos.codemap.ts._modules import Bindings, Module, Resolver, describe_root
from dokimos.codemap.ts._projects import Projects
from dokimos.core.models import AliasOrigin, Symbol

__all__ = ["Module", "RepoExtraction", "analyze_repo", "extract_source"]


class RepoExtraction(msgspec.Struct):
    symbols: dict[str, list[Symbol]]
    reused: set[str]
    interfaces: dict[str, Module]
    aliases: dict[str, dict[str, list[AliasOrigin]]]
    errors: dict[str, dict[str, str]]


def _binding_signature(binding: Bindings) -> str:
    """Hash only the binding fields consumed by extract_root so warm sync matches cold sync."""
    parts = (
        binding.imports,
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


def analyze_repo(
    changed_sources: Mapping[str, str],
    unchanged_paths: Iterable[str],
    configs: dict[str, bytes],
    assets: set[str],
    cached_interfaces: Mapping[str, Module],
    read_source: Callable[[str], str],
    excluded: Callable[[str], bool] | None = None,
) -> RepoExtraction:
    """Analyze one JS/TS repository in memory, reusing unchanged files when bindings hold."""
    modules: dict[str, Module] = {}
    roots: dict[str, SgNode] = {}
    for path, source in changed_sources.items():
        root = SgRoot(source, "tsx").root()
        roots[path] = root
        modules[path] = describe_root(root, source)
    for path in unchanged_paths:
        modules[path] = cached_interfaces[path]

    resolver = Resolver(Projects(configs, modules, assets, excluded), modules)
    symbols: dict[str, list[Symbol]] = {}
    reused: set[str] = set()
    aliases: dict[str, dict[str, list[AliasOrigin]]] = {}
    errors: dict[str, dict[str, str]] = {}
    for path in modules:
        binding = resolver.bind(path)
        aliases[path] = binding.aliases
        errors[path] = binding.errors
        digest = _binding_signature(binding)
        parsed = roots.get(path)
        if parsed is None and digest == modules[path].signature:
            reused.add(path)
            continue
        modules[path].signature = digest
        if parsed is None:
            parsed = SgRoot(read_source(path), "tsx").root()
        symbols[path] = extract_root(parsed, binding)
    return RepoExtraction(symbols, reused, modules, aliases, errors)
