"""Best-effort map usage counters stored separately from the Source Map."""

import fcntl
import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from hashlib import sha256
from itertools import islice, product
from pathlib import Path

import msgspec

from dokimos.core.files import ACTIVE_RUN_PREFIX, MAX_RUN, read_regular, safe_file

_MODES = ("context", "find", "trace", "impact", "unresolved", "sync", "unknown")
_OUTCOMES = ("ok", "invalid", "failed", "timeout")
_BUCKETS = frozenset("/".join(parts) for parts in product(("cli", "mcp"), _MODES, _OUTCOMES))
_MAX_BYTES = 1_048_576
_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_KEY = re.compile("[0-9a-f]{64}")
_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class _Counter(msgspec.Struct, forbid_unknown_fields=True):
    count: int
    total_bytes: int
    total_ms: int
    max_ms: int


class _Usage(msgspec.Struct, forbid_unknown_fields=True):
    workspace: dict[str, _Counter]
    runs: dict[str, dict[str, _Counter]]


def _decode(raw: bytes) -> _Usage:
    result = msgspec.json.decode(raw, type=_Usage)
    if any(not _KEY.fullmatch(key) for key in result.runs):
        raise ValueError("Invalid usage run key")
    for group in (result.workspace, *result.runs.values()):
        if group.keys() - _BUCKETS:
            raise ValueError("Invalid usage bucket")
        for value in group.values():
            totals = (value.count, value.total_bytes, value.total_ms, value.max_ms)
            if any(not 0 <= n < 2**63 for n in totals):
                raise ValueError("Invalid usage number")
    return result


def _run_key(run: str) -> str:
    return sha256(run.encode()).hexdigest()


def read_usage(path: Path, run: str | None = None) -> dict[str, object] | None:
    try:
        data = _decode(read_regular(path, limit=_MAX_BYTES))
    except (OSError, ValueError, OverflowError, RecursionError):
        return None
    result: dict[str, object] = {"workspace": msgspec.to_builtins(data.workspace)}
    if run and _RUN.fullmatch(run):
        result["run"] = msgspec.to_builtins(data.runs.get(_run_key(run), "unrecorded"))
    return result


def _started(runs: int, run: str) -> bool:
    """Keep standalone markers, but skip an empty journal even while its writer is starting."""
    try:
        folder = os.open(run, _FLAGS | os.O_DIRECTORY, dir_fd=runs)
    except FileNotFoundError:
        return True
    try:
        info = os.stat("report.jsonl", dir_fd=folder, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or not safe_file(info, limit=MAX_RUN):
            raise PermissionError
        return info.st_size > 0
    finally:
        os.close(folder)


def _active(folder: int) -> tuple[set[str], bool]:
    with suppress(OSError):
        runs = os.open("runs", _FLAGS | os.O_DIRECTORY, dir_fd=folder)
        try:
            with os.scandir(runs) as entries:
                active = {
                    _run_key(run)
                    for entry in islice(entries, 4096)
                    if entry.name.startswith(ACTIVE_RUN_PREFIX)
                    and _RUN.fullmatch(run := entry.name.removeprefix(ACTIVE_RUN_PREFIX))
                    and safe_file(entry.stat(follow_symlinks=False))
                    and entry.is_file(follow_symlinks=False)
                    and _started(runs, run)
                }
                return active, next(entries, None) is None
        finally:
            os.close(runs)
    return set(), False


@contextmanager
def _read_existing(folder: int) -> Iterator[_Usage]:
    try:
        fd = os.open("usage.json", os.O_RDONLY | _FLAGS, dir_fd=folder)
    except FileNotFoundError:
        yield _Usage({}, {})
        return
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not safe_file(info, limit=_MAX_BYTES):
            raise PermissionError("Unsafe usage file")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield _decode(stream.read(_MAX_BYTES + 1))


def _replace(folder: int, raw: bytes) -> None:
    name = ".usage-" + secrets.token_hex(12)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FLAGS, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(fd, 0o600)
            stream.write(raw)
        os.replace(name, "usage.json", src_dir_fd=folder, dst_dir_fd=folder)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name, dir_fd=folder)


def _update(group: dict[str, _Counter], bucket: str, size: int, ms: int) -> None:
    counter = group.setdefault(bucket, _Counter(0, 0, 0, 0))
    counter.count += 1
    counter.total_bytes += size
    counter.total_ms += ms
    counter.max_ms = max(counter.max_ms, ms)


def _open_workspace(path: Path) -> int:
    path = path.absolute()
    if ".." in path.parts:
        raise ValueError("Expected a direct workspace path")
    fd = os.open(path.anchor, os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, _FLAGS | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError("Unsafe workspace")
        return os.dup(fd)
    finally:
        os.close(fd)


def _bounded_usage(data: _Usage, active: set[str]) -> bytes:
    raw = msgspec.json.encode(data)
    if len(raw) <= _MAX_BYTES:
        return raw
    excess = len(raw) - _MAX_BYTES
    for key in sorted(data.runs, key=active.__contains__):
        removed = data.runs.pop(key)
        excess -= len(msgspec.json.encode(removed)) + len(key) + 3
        if excess <= 0:
            break
    return msgspec.json.encode(data)


def record_usage(database: Path, surface: str, mode: str, outcome: str, size: int, ms: int) -> None:
    bucket = f"{surface}/{mode if mode in _MODES else 'unknown'}/{outcome}"
    if bucket not in _BUCKETS:
        return
    with suppress(OSError, ValueError, OverflowError, RecursionError):
        folder = _open_workspace(database.parent)
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with _read_existing(folder) as data:
                _update(data.workspace, bucket, size, ms)
                active, complete = _active(folder)
                if complete and len(active) == 1:
                    (run,) = active
                    _update(data.runs.setdefault(run, {}), bucket, size, ms)
                raw = _bounded_usage(data, active)
                if len(raw) <= _MAX_BYTES:
                    _replace(folder, raw)
        finally:
            os.close(folder)
