"""Resolve local TS project options only from the sync inventory."""

import fnmatch
import json
import posixpath as pp
import re
from collections.abc import Callable, Iterable
from typing import Any

import msgspec


class Options(msgspec.Struct):
    base: str | None = None
    directory: str = ""
    paths: dict[str, list[str]] = {}
    includes: dict[str, list[str]] = {}
    error: str = ""


_DEFAULT_OPTIONS = Options()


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
        self.assets = assets
        self.configs = configs
        self.files = set(files)
        self.cache: dict[str, Options] = {}
        self._owners: dict[str, Options] = {}
        self._resolved: dict[tuple[str, str, int], tuple[str, str, bool]] = {}
        self.references: dict[str, list[str]] = {}
        self.modules: dict[str, list[str]] = {}
        for path in self.files:
            stem = pp.splitext(path)[0]
            self.modules.setdefault(stem, []).append(path)
            if stem == "index":
                self.modules.setdefault(".", []).append(path)
            if stem.endswith("/index"):
                self.modules.setdefault(stem[:-6], []).append(path)

    def options(self, path: str, depth: int = 0) -> Options:
        if depth >= 16:
            raise ValueError
        if path in self.cache:
            return self.cache[path]
        obj = decode(self.configs[path])
        folder = pp.dirname(path)
        opts = Options()
        if "extends" in obj:
            parent = obj["extends"]
            if not isinstance(parent, str) or not parent.startswith("."):
                raise ValueError
            base = local(folder, parent)
            if not base.endswith(".json"):
                base += ".json"
            inherited = self.options(base, depth + 1)
            opts = msgspec.structs.replace(inherited, includes=inherited.includes.copy())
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

    def _find_owner(self, path: str) -> Options:
        folder = pp.dirname(path)
        while True:
            for name in ("tsconfig.json", "jsconfig.json"):
                config = pp.join(folder, name)
                if config not in self.configs:
                    continue
                try:
                    pending = [(config, frozenset[str]())]
                    visited = set()
                    owners = []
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

                        def matches(pattern: str) -> bool:
                            if pattern == "." or path.startswith(pattern + "/"):
                                return True
                            parts = path.split("/")
                            positions = {0}
                            for part in pattern.split("/"):
                                if not positions:
                                    return False
                                if part == "**":
                                    positions = set(range(min(positions), len(parts) + 1))
                                else:
                                    positions = {
                                        i + 1
                                        for i in positions
                                        if i < len(parts) and fnmatch.fnmatchcase(parts[i], part)
                                    }
                            return len(parts) in positions

                        default_owner = not pp.dirname(current) or path.startswith(pp.dirname(current) + "/")
                        included = (
                            any(map(matches, inc["include"]))
                            if "include" in inc
                            else ("files" not in inc and default_owner)
                        )
                        if path in inc.get("files", []) or (
                            included and not any(map(matches, inc.get("exclude", [])))
                        ):
                            owners.append(opts)
                    if len(owners) == 1:
                        return owners[0]
                    if len(owners) > 1:
                        return Options(error="ambiguous project")
                except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
                    return Options(error="unsupported project config")
            if not folder:
                return _DEFAULT_OPTIONS
            folder = pp.dirname(folder)

    def candidates(self, path: str) -> list[str]:
        if path in self.files:
            return [path]
        return self.modules.get(re.sub(r"\.[jt]sx?$", "", path), [])

    def resolve(self, path: str, module: str, opts: Options) -> tuple[str, str, bool]:
        """Return a unique local file, a failure reason, and whether an alias was used."""
        folder = pp.dirname(path)
        key = (folder, module, id(opts))
        if key not in self._resolved:
            self._resolved[key] = self._resolve_uncached(folder, module, opts)
        return self._resolved[key]

    def _resolve_uncached(self, folder: str, module: str, opts: Options) -> tuple[str, str, bool]:
        relative = module.startswith(".")
        pattern = ""
        try:
            if relative:
                choices = [local(folder, module)]
            else:
                if opts.error:
                    return "", opts.error, False
                if re.match(r"^[\w+.-]+:", module):
                    return "", "", False
                best: tuple[bool, int] = (False, -1)
                part = ""
                for p in opts.paths:
                    pre, star, suf = p.partition("*")
                    matched = p == module or (
                        bool(star)
                        and len(module) >= len(p) - 1
                        and module.startswith(pre)
                        and module.endswith(suf)
                    )
                    if matched and (score := (p == module, len(pre))) > best:
                        best, pattern, part = score, p, module[len(pre) : len(module) - len(suf)]
                choices = [
                    local(opts.base or opts.directory, v.replace("*", part))
                    for v in opts.paths.get(pattern, [])
                ]
                if pattern in ("", "*") and opts.base is not None and not module.startswith("/"):
                    choices.append(local(opts.base, module))
            for choice in choices:
                found = self.candidates(choice)
                if len(found) > 1:
                    return "", "multiple candidates", not relative
                if found:
                    return found[0], "", not relative
                if choice.removesuffix("?raw") in self.assets or choice + ".json" in self.assets:
                    return "", "asset import", not relative
            if pattern not in ("", "*") and self.excluded and any(self.excluded(p) for p in choices):
                return "", "target excluded", True
        except ValueError:
            return "", "outside root", not relative
        if relative or pattern not in ("", "*"):
            return "", "no local target", not relative
        return "", "", False
