"""Validate direct and recursive inspection of plugin and configured source files."""

import os
import re
import stat
from collections.abc import Iterator

_SOURCE = re.compile(r".+\.(tsx?|jsx?|cs|graphql|gql|html|s?css|json|md)")

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_PRIVATE_NAME = re.compile(
    r"/\.|secret|credential|passw|passphrase|passcode|token|private|environment|dotenv"
    r"|/(appsettings[^/]*|local\.settings|launchsettings)\.json(/|$)"
    r"|key(store|file|chain|ring|pair|vault)|(api|access|auth|signing|encryption|master|ssh|rsa)-?key"
    r"|(?<![a-z])(env|creds?|id[-_](rsa|dsa|ecdsa|ed25519))(?![a-z])|\.allow(?![a-z])"
    r"|(?<![a-z])(?!(?:mon|hot|tur|don|on)keys?(?![a-z]))[a-z]*keys?(?![a-z]|-(code|board|down|up|press|event|frame|bind|stroke|pad|map))"
)


def _private(path: str) -> bool:
    return bool(_PRIVATE_NAME.search(f"{_CAMEL.sub('-', path)}\n{path}".lower()))


_PLUGIN_FOLDERS = {"lib", "hooks", "skills", "docs", "scripts"}
_PLUGIN_FILES = {
    "GLOSSARY.md",
    ".claude-plugin/plugin.json",
    "lib/dokimos/core/report/_env.py",
    "scripts/check-env",
}
_SEARCH_GLOB = re.compile(r"[A-Za-z0-9_.*?/-]{1,500}")
_GREP_FIELDS = {
    "path",
    "pattern",
    "glob",
    "type",
    "output_mode",
    "-i",
    "-n",
    "-B",
    "-A",
    "-C",
    "context",
    "-o",
    "head_limit",
    "offset",
    "multiline",
}


def _plugin_path(path: str, root: str) -> os.stat_result | None:
    relative = path.removeprefix(root + "/")
    if relative == path or not relative.isprintable() or set(relative.split("/")) & {"", ".", ".."}:
        return None
    if relative not in _PLUGIN_FILES:
        if relative.partition("/")[0] not in _PLUGIN_FOLDERS or _private("/" + relative):
            return None
    if os.path.realpath(path) == os.path.realpath(root) + "/" + relative:
        return os.lstat(path)
    return None


def _search_tree(path: str, plugin_root: str | None) -> bool:
    pending = [path]
    remaining = 4096
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                remaining -= 1
                relative = entry.path.removeprefix(plugin_root + "/") if plugin_root else ""
                if (
                    remaining < 0
                    or not entry.name.isprintable()
                    or relative not in _PLUGIN_FILES
                    and _private("/" + entry.name)
                ):
                    return False
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(entry.path)
                elif not _safe_file(entry.name, info, plugin_root):
                    return False
    return True


def _search_glob(pattern: object) -> bool:
    return bool(
        isinstance(pattern, str)
        and _SEARCH_GLOB.fullmatch(pattern)
        and not pattern.startswith("-")
        and not _private("/" + pattern)
        and not set(pattern.split("/")) & {"", ".", ".."}
    )


def _search_args(tool: str, args: dict[str, object]) -> bool:
    pattern = args.get("pattern")
    if not isinstance(pattern, str) or not pattern or pattern.startswith("-") or "\0" in pattern:
        return False
    if tool == "Glob":
        if args.keys() - {"path", "pattern"} or not _search_glob(pattern):
            return False
    elif args.keys() - _GREP_FIELDS or ("glob" in args and not _search_glob(args["glob"])):
        return False
    if "type" in args and not re.fullmatch(r"[a-z0-9]+", str(args["type"])):
        return False
    return True


def _safe_file(path: str, info: os.stat_result, plugin_root: str | None) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and (plugin_root is not None or _SOURCE.fullmatch(path) is not None)
    )


def safe_inspection(tool: str, args: dict[str, object], plugin_root: str, roots: Iterator[str]) -> bool:
    path = args.get("file_path" if tool == "Read" else "path")
    if not isinstance(path, str) or len(path) > 4096 or not path.isprintable():
        return False
    if tool != "Read" and (any(c in path for c in "*?[]{}!\\") or not _search_args(tool, args)):
        return False
    if path == plugin_root or path.startswith(plugin_root + "/"):
        info = _plugin_path(path, plugin_root)
        if info is None:
            return False
        plugin = plugin_root
    else:
        if _private(path) or os.path.realpath(path) != path:
            return False
        info = os.lstat(path)
        directory = stat.S_ISDIR(info.st_mode)
        if not any(path.startswith(root + "/") or directory and path == root for root in roots):
            return False
        plugin = None
    if stat.S_ISDIR(info.st_mode):
        return tool != "Read" and _search_tree(path, plugin)
    return tool != "Glob" and _safe_file(path, info, plugin)


__all__ = ["safe_inspection"]
