"""Find map inputs on disk without following folder links."""

import os
import stat
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from blake3 import blake3

from dokimos.codemap import ts
from dokimos.core import SettingsError
from dokimos.core.files import regular_file
from dokimos.store.codemap_store import MapChanged

ALWAYS_SKIP = frozenset({".git", ".dokimos", "node_modules"})
BUILD_SKIP = frozenset({"dist", "build", "bin", "obj", ".venv"})
BUILD_ENTRIES = 10_000
_SOURCE_BYTES = 32 * 1024 * 1024


def read_bytes(file: Path, listed_info: os.stat_result | None = None) -> bytes:
    try:
        with regular_file(file) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
            info = os.fstat(fd)
            if listed_info is not None and (
                info.st_size != listed_info.st_size or not os.path.samestat(info, listed_info)
            ):
                raise ValueError
            data = stream.read(info.st_size + 1) if info.st_size <= _SOURCE_BYTES else None
    except (OSError, ValueError) as exc:
        raise MapChanged("Map inputs changed") from exc
    if data is None:
        raise SettingsError("A source file exceeds 32 MiB. Split or exclude it before syncing again.")
    if len(data) != info.st_size:
        raise MapChanged("Map inputs changed")
    return data


def read_again(file: Path, digest: str) -> bytes:
    """Read a file already hashed in this sync, so callers need not hold its text. Never follows links."""
    data = read_bytes(file)
    if blake3(data).hexdigest() != digest:
        raise MapChanged("Map inputs changed")
    return data


def in_build_folder(path: str) -> bool:
    folders = path.split("/")[:-1]
    return not BUILD_SKIP.isdisjoint(folders) and ALWAYS_SKIP.isdisjoint(folders)


def walk(
    root_str: str, include: Callable[[str], bool], build_folders: list[tuple[str, str]]
) -> Iterator[tuple[str, str, os.stat_result]]:
    """Walk a root without following links. Add each skipped build folder to `build_folders`."""
    root_real = os.path.realpath(root_str)
    sep = os.sep
    stack: list[tuple[str, str]] = [(root_str, "")]
    while stack:
        folder, prefix = stack.pop()
        if prefix:
            rel = prefix[:-1] if sep == "/" else prefix[:-1].replace("/", sep)
            if os.path.realpath(folder) != root_real + sep + rel:
                continue
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: e.name)
        dirs: list[tuple[str, str]] = []
        for entry in entries:
            name = entry.name
            if name in ALWAYS_SKIP:
                continue
            if entry.is_dir(follow_symlinks=False):
                (build_folders if name in BUILD_SKIP else dirs).append((entry.path, prefix + name + "/"))
                continue
            if name in BUILD_SKIP or not include(prefix + name):
                continue
            info = entry.stat(follow_symlinks=False)
            mode = info.st_mode
            if stat.S_ISREG(mode) or (stat.S_ISLNK(mode) and ts.config_file(name)):
                yield prefix + name, entry.path, info
        for item in reversed(dirs):
            stack.append(item)


def listed(root_str: str, paths: Iterable[str]) -> Iterator[tuple[str, str, os.stat_result]]:
    # Recheck directories on the pre-commit scan, including replacements during parsing.
    sep = os.sep
    for path in sorted(paths):
        file = root_str + sep + (path if sep == "/" else path.replace("/", sep))
        parent = os.path.dirname(file)
        if os.path.realpath(parent) != parent:
            continue
        try:
            info = os.lstat(file)
        except (FileNotFoundError, NotADirectoryError):
            continue
        mode = info.st_mode
        if stat.S_ISREG(mode) or (stat.S_ISLNK(mode) and ts.config_file(path)):
            yield path, file, info


def count_sources(folders: list[tuple[str, str]], source: Callable[[str], bool]) -> tuple[int, bool]:
    """Count source files in build folders. The flag marks a count cut short by the bound or a read error."""
    pending = deque(folders)
    count = seen = 0
    partial = False
    while pending:
        folder, prefix = pending.popleft()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if seen == BUILD_ENTRIES:
                        return count, True
                    seen += 1
                    path = prefix + entry.name
                    if entry.name in ALWAYS_SKIP:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        pending.append((entry.path, path + "/"))
                    elif entry.is_file(follow_symlinks=False) and source(path):
                        count += 1
        except OSError:
            partial = True
    return count, partial
