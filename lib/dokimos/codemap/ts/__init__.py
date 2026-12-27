"""Deep in-process JS/TS Source Map analyzer. Parses each changed file once."""

from collections.abc import Callable, Collection, Iterable, Mapping
from hashlib import sha256
from itertools import chain

import msgspec
from ast_grep_py import SgNode, SgRoot

from dokimos.codemap.ts import _frames
from dokimos.codemap.ts._extract import _OWNER_KINDS, extract_root
from dokimos.codemap.ts._guards import escapes
from dokimos.codemap.ts._modules import Bindings, Module, describe_root, expression_value
from dokimos.codemap.ts._projects import Projects, config_file
from dokimos.codemap.ts._resolve import Resolver
from dokimos.core.models import Symbol

__all__ = [
    "Module",
    "Projects",
    "config_file",
    "describe_root",
    "escapes",
    "expression_value",
    "RepoExtraction",
    "RepoInputs",
    "analyze_repo",
    "extract_source",
    "owns_label",
]


class RepoExtraction(msgspec.Struct):
    symbols: dict[str, list[Symbol]]
    reused: set[str]
    interfaces: dict[str, Module]
    updated: set[str] = set()
    limitations: dict[str, tuple[str, bool]] = {}


class RepoInputs(msgspec.Struct, frozen=True):
    read_source: Callable[[str], str]
    configs: dict[str, bytes] = {}
    assets: set[str] = set()
    excluded: Callable[[str], bool] | None = None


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
        binding.lists,
        binding.types,
    )
    return sha256(msgspec.json.encode(parts)).hexdigest()


def owns_label(source: str, declaration: int, line: int) -> bool:
    """Require the JSX label to belong to the mapped component declaration."""
    root = SgRoot(source, "tsx").root()
    owners = [
        node
        for kind in _OWNER_KINDS
        for node in root.find_all(kind=kind)
        if (name := node.field("name")) and name.range().start.line + 1 == declaration
    ]
    if len(owners) != 1:
        return False
    for element in root.find_all(kind="jsx_element"):
        if element.range().start.line + 1 == line:
            owner = next((node for node in element.ancestors() if node.kind() in _OWNER_KINDS), None)
            return owner == owners[0]
    return False


def extract_source(source: str) -> list[Symbol]:
    """Parse and extract one standalone JS/TS file in a single AST pass."""
    root = SgRoot(source, "tsx").root()
    info = describe_root(root, source)
    bindings = Bindings(
        imports={key: mod + "#" + name for key, (mod, name) in info.imports.items()},
        exports=info.local_exports(),
        documents=info.documents,
        routes=info.routes,
    )
    return extract_root(root, bindings)


_MAX_AST_CACHE_BYTES = 256 * 1024


def _parse_changes(
    paths: Collection[str], read_source: Callable[[str], str]
) -> tuple[dict[str, Module], dict[str, SgNode]]:
    modules = {}
    roots = {}
    cached_bytes = 0
    for path in paths:
        source = read_source(path)
        root = SgRoot(source, "tsx").root()
        modules[path] = describe_root(root, source)
        if cached_bytes + len(source) <= _MAX_AST_CACHE_BYTES:
            roots[path] = root
            cached_bytes += len(source)
    return modules, roots


def _can_reuse(paths: set[str], changed: dict[str, Module], cached: Mapping[str, Module]) -> bool:
    return paths == cached.keys() and all(
        (prior := cached.get(path)) is not None and mod.same_interface(prior) for path, mod in changed.items()
    )


def analyze_repo(
    changed: Collection[str],
    unchanged_paths: Iterable[str],
    cached: Mapping[str, Module],
    inputs: RepoInputs,
    *,
    same_env: bool = False,
) -> RepoExtraction:
    """Analyze one JS/TS repository in memory, reusing unchanged files when bindings hold."""
    modules, roots = _parse_changes(changed, inputs.read_source)
    result = RepoExtraction({}, set(), modules)
    unchanged = list(unchanged_paths)
    projects = Projects(inputs.configs, chain(modules, unchanged), inputs.assets, inputs.excluded)
    if same_env and _can_reuse(projects.files, modules, cached):
        result.reused.update(unchanged)
        if not modules:
            return result
        resolver = Resolver(projects, lambda path: modules[path] if path in modules else cached[path])
    else:
        preload = getattr(cached, "preload", None)
        if callable(preload):
            preload()
        modules.update((path, cached[path]) for path in unchanged)
        resolver = Resolver(projects, modules.__getitem__)
    for path, mod in modules.items():
        binding = resolver.bind(path)
        prev_aliases, prev_errors = mod.aliases, mod.errors
        mod.aliases, mod.errors = binding.aliases, binding.errors
        digest = _binding_signature(binding)
        if path not in changed and digest == mod.signature:
            result.reused.add(path)
            if mod.aliases != prev_aliases or mod.errors != prev_errors:
                result.updated.add(path)
            continue
        mod.signature = digest
        parsed = roots.pop(path, None) or SgRoot(inputs.read_source(path), "tsx").root()
        result.limitations[path] = binding.project_error, bool(parsed.find(kind="ERROR"))
        result.symbols[path] = _frames.annotate(extract_root(parsed, binding), parsed, binding, path)
    return result
