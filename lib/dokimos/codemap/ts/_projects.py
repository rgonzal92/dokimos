"""Resolve local TS project options only from the sync inventory."""

import json
import posixpath as pp
import re
from collections.abc import Callable, Iterable
from functools import lru_cache
from typing import Any

import msgspec

from dokimos.core.models import AliasOrigin
from dokimos.core.sanitize import mask, private


def config_file(path: str, *, frames: bool = False) -> bool:
    return bool(re.fullmatch(r"(ts|js)config(?:\..+)?\.json", pp.basename(path))) or (
        frames
        and path.endswith(".config.json")
        and not private(path)
        and mask(path) == path
        and not re.search(r"(?:^|/)[.]|private|auth|key|cert|login|vault", path, re.I)
    )


def _stem(path: str) -> str:
    return re.sub(r"\.[jt]sx?$", "", path)


def _seg_regex(seg: str) -> str:
    """Treat ] after an optional ! or ^ as a class member, so [] on its own stays literal."""

    def token(match: re.Match[str]) -> str:
        if match[0] == "*":
            return "[^/]*"
        if match[0] == "?":
            return "[^/]"
        if match[1] is None:
            return re.escape(match[0])
        negated = match[1].startswith("!")
        chars = match[1].removeprefix("!")
        chars = chars.replace("\\", r"\\").replace("[", r"\[").replace("--", r"\-\-")
        if chars.startswith("^"):
            chars = "\\" + chars
        return f"(?!/)[^{chars}]" if negated else f"(?!/)[{chars}]"

    return re.sub(r"\[([!^]?+\]?+[^]]*+)\]|.", token, seg, flags=re.S)


@lru_cache(maxsize=512)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    parts: list[str] = []
    for part in pattern.split("/"):
        if part == "**" and parts and parts[-1] == "**":
            continue
        parts.append(part)
    if parts == ["**"]:
        return re.compile(r"\A.*\Z", re.S)
    chunks: list[str] = [r"\A"]
    i = 0
    if parts[0] == "**":
        chunks.append("(?:.+/)?")
        i = 1
    while i < len(parts):
        chunks.append(_seg_regex(parts[i]))
        if i + 1 < len(parts):
            if parts[i + 1] == "**":
                if i + 2 == len(parts):
                    chunks.append("(?:/.*)?")
                    break
                chunks.append("(?:/|/.+/)")
                i += 2
                continue
            chunks.append("/")
        i += 1
    chunks.append(r"\Z")
    return re.compile("".join(chunks), re.S)


def _match_glob(pattern: str, compiled: re.Pattern[str], path: str) -> bool:
    return pattern == "." or path.startswith(pattern + "/") or bool(compiled.match(path))


type _CompiledNode = tuple[
    Options,
    str,
    tuple[tuple[str, re.Pattern[str]], ...] | None,
    tuple[tuple[str, re.Pattern[str]], ...],
    frozenset[str] | None,
]


def _covers(node: _CompiledNode, path: str) -> bool:
    _, prefix, include, exclude, files = node
    if files is not None and path in files:
        return True
    if include is None:
        included = files is None and path.startswith(prefix)
    else:
        included = any(_match_glob(p, rx, path) for p, rx in include)
    return included and not any(_match_glob(p, rx, path) for p, rx in exclude)


class Options(msgspec.Struct):
    base: str | None = None
    directory: str = ""
    paths: dict[str, list[str]] = {}
    includes: dict[str, list[str]] = {}
    error: str = ""

    def agrees(self, other: "Options") -> bool:
        if (self.base, self.directory, self.paths) != (other.base, other.directory, other.paths):
            return False
        if list(self.paths) == list(other.paths):
            return True

        def ties(opts: Options) -> dict[str, list[str]]:
            groups: dict[str, list[str]] = {}
            for key in opts.paths:
                if "*" in key:
                    groups.setdefault(key.partition("*")[0], []).append(key)
            return groups

        return ties(self) == ties(other)

    def choices(self, module: str) -> tuple[str, list[str]]:
        best: tuple[bool, int] = (False, -1)
        pattern = part = ""
        for key in self.paths:
            prefix, star, suffix = key.partition("*")
            if key != module and not (
                star and len(module) >= len(key) - 1 and module.startswith(prefix) and module.endswith(suffix)
            ):
                continue
            score = key == module, len(prefix)
            if score > best:
                best, pattern = score, key
                part = module[len(prefix) : len(module) - len(suffix)]
        paths = [
            local(self.base or self.directory, v.replace("*", part)) for v in self.paths.get(pattern, [])
        ]
        if pattern in ("", "*") and self.base is not None and not module.startswith("/"):
            paths.append(local(self.base, module))
        return pattern, paths


_DEFAULT_OPTIONS = Options()
_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx")


def local(directory: str, path: str) -> str:
    result = pp.normpath(pp.join(directory, path))
    if result.startswith(("/", "../")) or result == ".." or any(c in result for c in "\\:#\0"):
        raise ValueError("outside root")
    return result


def decode(data: bytes) -> dict[str, Any]:
    # Keep comment delimiters and trailing commas inside strings intact.
    text = data.decode("utf-8-sig")
    string = r'"(?:[^"\\]++|\\.)*"'
    text = re.sub(
        string + r"|//[^\r\n]*|/\*.*?\*/", lambda m: m[0] if m[0].startswith('"') else " ", text, flags=re.S
    )
    text = re.sub(string + r"|,(?=\s*[}\]])", lambda m: "" if m[0] == "," else m[0], text)
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError
    return value


def strings(value: object) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(s, str) and s for s in value):
        raise ValueError
    return value


class Projects:
    def __init__(
        self,
        configs: dict[str, bytes],
        files: Iterable[str],
        assets: set[str],
        excluded: Callable[[str], bool] | None = None,
    ):
        self.excluded = excluded
        self.frame_files = {
            p: data for p, data in configs.items() if not config_file(p) and config_file(p, frames=True)
        }
        # Keep dynamic imports and re-exports on the asset path, including cached bindings.
        self.assets = assets | self.frame_files.keys()
        self.configs = {p: d for p, d in configs.items() if p not in self.frame_files}
        self.files = set(files)
        self.cache: dict[str, Options] = {}
        self._owners: dict[str, Options] = {}
        self._dag_cache: dict[str, tuple[_CompiledNode, ...] | Options] = {}
        self._resolved: dict[tuple[str, str, int], tuple[str, str, bool]] = {}
        self._outside: dict[str, bool] = {}
        self.references: dict[str, list[str]] = {}
        self.modules: dict[str, list[str]] = {}
        for path in self.files:
            stem = pp.splitext(path)[0]
            self.modules.setdefault(stem, []).append(path)
            if stem == "index":
                self.modules.setdefault(".", []).append(path)
            if stem.endswith("/index"):
                self.modules.setdefault(stem[:-6], []).append(path)

    def _inherit(self, folder: str, parent: object, depth: int) -> Options:
        if not isinstance(parent, str) or not parent.startswith("."):
            raise ValueError
        base = local(folder, parent)
        inherited = self.options(base if base.endswith(".json") else base + ".json", depth + 1)
        return msgspec.structs.replace(inherited, includes=inherited.includes.copy())

    def options(self, path: str, depth: int = 0) -> Options:
        if depth >= 16:
            raise ValueError
        if path in self.cache:
            return self.cache[path]
        obj = decode(self.configs[path])
        folder = pp.dirname(path)
        opts = self._inherit(folder, obj["extends"], depth) if "extends" in obj else Options()
        co = obj.get("compilerOptions", {})
        if not isinstance(co, dict):
            raise ValueError
        if "baseUrl" in co:
            opts.base = local(folder, co["baseUrl"])
        if "paths" in co:
            opts.directory = folder
            opts.paths = {key: strings(values) for key, values in co["paths"].items()}
            if any(not key or key.count("*") > 1 or not values for key, values in opts.paths.items()):
                raise ValueError
        for key in ("include", "exclude", "files"):
            if key in obj:
                opts.includes[key] = [local(folder, v) for v in strings(obj[key])]
        refs = []
        for entry in obj.get("references", []):
            dest = local(folder, entry["path"])
            refs.append(dest if dest.endswith(".json") else pp.normpath(pp.join(dest, "tsconfig.json")))
        self.references[path] = refs
        self.cache[path] = opts
        return opts

    def owner(self, path: str) -> Options:
        if path not in self._owners:
            self._owners[path] = self._find_owner(path)
        return self._owners[path]

    def _dag(self, config: str) -> tuple[_CompiledNode, ...] | Options:
        if config in self._dag_cache:
            return self._dag_cache[config]
        try:
            pending = [(config, frozenset[str]())]
            visited: set[str] = set()
            nodes: list[_CompiledNode] = []
            while pending:
                current, ancestors = pending.pop()
                if current in ancestors:
                    raise ValueError
                if current in visited:
                    continue
                visited.add(current)
                if len(visited) > 64:
                    raise ValueError
                opts = self.options(current)
                pending.extend((r, ancestors | {current}) for r in self.references[current])
                inc = opts.includes
                folder = pp.dirname(current)
                prefix = folder + "/" if folder else ""
                inc_globs = tuple((p, _compile_glob(p)) for p in inc["include"]) if "include" in inc else None
                exc_globs = tuple((p, _compile_glob(p)) for p in inc.get("exclude", ()))
                files = frozenset(inc["files"]) if "files" in inc else None
                nodes.append((opts, prefix, inc_globs, exc_globs, files))
            result: tuple[_CompiledNode, ...] | Options = tuple(nodes)
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
            result = Options(error="unsupported project config")
        self._dag_cache[config] = result
        return result

    def _find_owner(self, path: str) -> Options:
        folder = pp.dirname(path)
        while True:
            for name in ("tsconfig.json", "jsconfig.json"):
                config = pp.join(folder, name)
                if config not in self.configs:
                    continue
                dag = self._dag(config)
                if isinstance(dag, Options):
                    return dag
                owners = [node[0] for node in dag if _covers(node, path)]
                if owners:
                    if all(owners[0].agrees(o) for o in owners[1:]):
                        return owners[0]
                    return Options(error="ambiguous project")
            if not folder:
                return _DEFAULT_OPTIONS
            folder = pp.dirname(folder)

    def candidates(self, path: str) -> list[str]:
        if path in self.files:
            return [path]
        return self.modules.get(_stem(path), [])

    def _unindexed(self, path: str) -> bool:
        """Check the names that candidates() would match for a file outside the index."""
        if self.excluded and path not in self._outside:
            stem = _stem(path)
            names = [pp.normpath(stem + end + ext) for end in ("", "/index") for ext in _EXTENSIONS]
            self._outside[path] = any(map(self.excluded, names))
        return self._outside.get(path, False)

    def resolve(
        self,
        path: str,
        module: str,
        opts: Options,
        configs: dict[str, tuple[str, bytes]] | None = None,
        binding: AliasOrigin | None = None,
    ) -> tuple[str, str, bool]:
        """Return a unique local file, a failure reason, and whether an alias was used."""
        folder = pp.dirname(path)
        key = (folder, module, id(opts))
        if key not in self._resolved:
            self._resolved[key] = self._resolve_uncached(folder, module, opts)
        dest, error, alias = self._resolved[key]
        if dest and error == "asset import":
            if configs is not None and binding and binding.key == "default":
                configs[binding.handle] = dest, self.frame_files[dest]
            return "", error, alias
        return dest, error, alias

    def _resolve_uncached(self, folder: str, module: str, opts: Options) -> tuple[str, str, bool]:
        relative = module.startswith(".")
        pattern = ""
        try:
            if relative:
                choices = [local(folder, module)]
            else:
                if opts.error or re.match(r"^[\w+.-]+:", module):
                    return "", opts.error, False
                pattern, choices = opts.choices(module)
            for choice in choices:
                found = self.candidates(choice)
                if len(found) > 1:
                    return "", "multiple candidates", not relative
                if found:
                    return found[0], "", not relative
                if choice.removesuffix("?raw") in self.assets or choice + ".json" in self.assets:
                    return choice if choice in self.frame_files else "", "asset import", not relative
            if pattern not in ("", "*") and any(map(self._unindexed, choices)):
                return "", "target excluded", True
        except ValueError:
            return "", "outside root", not relative
        if relative or pattern not in ("", "*"):
            return "", "no local target", not relative
        return "", "", False
