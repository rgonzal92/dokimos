"""Write private run artifacts (screenshots and opt-in raw console logs) beside report.jsonl."""

import fcntl
import os
import stat
from collections.abc import Sequence
from pathlib import Path
from secrets import token_hex
from tempfile import NamedTemporaryFile

import msgspec

from dokimos.core.files import safe_file
from dokimos.core.report._env import ReportEnv
from dokimos.core.report._validation import check_id

RAW_CONSOLE_FILE = "console-raw.jsonl"
RAW_TEXT_LIMIT = 8192
RAW_URL_LIMIT = 2048
RAW_BATCH_LIMIT = 24
RAW_RUN_LIMIT = 256 * 1024


class RawConsoleEntry(msgspec.Struct, frozen=True, omit_defaults=True):
    kind: str
    at_ms: int
    phase: str
    type: str
    text: str
    url: str = ""
    line: int = 0
    column: int = 0
    grant: str = ""


class _SavedRawConsole(msgspec.Struct, frozen=True, omit_defaults=True):
    batch: str
    index: int
    kind: str
    at_ms: int
    phase: str
    type: str
    text: str
    url: str = ""
    line: int = 0
    column: int = 0
    grant: str = ""


def _run_folder(env: ReportEnv, run: str, *, strict_mode: bool = False) -> Path:
    check_id(run, "run")
    if env.runs_dir is not None or (env.workspace / ".dokimos").is_symlink():
        raise PermissionError
    folder = env.runs / run
    for directory in (env.runs, folder):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise PermissionError
        if strict_mode:
            info = directory.lstat()
            owned = info.st_uid == os.getuid() and stat.S_ISDIR(info.st_mode)
            if not owned or (env.private and stat.S_IMODE(info.st_mode) != 0o700):
                raise PermissionError
    return folder


def save_png(env: ReportEnv, run: str, png: bytes, *, failed: bool) -> str:
    folder = _run_folder(env, run)
    label = "fail" if failed else "step"
    path = folder / f"{label}-{env.now_ms()}-{token_hex(4)}.png"
    with NamedTemporaryFile(dir=folder, prefix=".", delete_on_close=False) as stream:
        stream.write(png)
        stream.close()
        os.replace(stream.name, path)
    return str(path.relative_to(env.workspace))


def _encode_raw(batch: str, entries: Sequence[RawConsoleEntry], existing_size: int) -> bytearray:
    payload = bytearray()
    for index, entry in enumerate(entries[:RAW_BATCH_LIMIT], 1):
        record = _SavedRawConsole(
            batch,
            index,
            entry.kind,
            entry.at_ms,
            entry.phase,
            entry.type,
            entry.text[:RAW_TEXT_LIMIT],
            entry.url[:RAW_URL_LIMIT],
            entry.line,
            entry.column,
            entry.grant,
        )
        encoded = msgspec.json.encode(record) + b"\n"
        if existing_size + len(payload) + len(encoded) > RAW_RUN_LIMIT:
            break
        payload.extend(encoded)
    return payload


def save_raw_console(env: ReportEnv, run: str, batch: str, entries: Sequence[RawConsoleEntry]) -> bool:
    """Append bounded raw console entries to owner-only console-raw.jsonl (ADR-0016)."""
    if not entries:
        return False
    try:
        folder = _run_folder(env, run, strict_mode=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(folder / RAW_CONSOLE_FILE, flags, 0o600)
        with os.fdopen(fd, "ab"):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not safe_file(
                info, private=env.private, limit=RAW_RUN_LIMIT
            ):
                return False
            payload = _encode_raw(batch, entries, info.st_size)
            if not payload:
                return False
            written = os.write(fd, payload) == len(payload)
            os.fsync(fd)
            return written
    except (OSError, ValueError):
        return False
