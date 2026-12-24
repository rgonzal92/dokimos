"""Coordinate active runs and unrecorded actions under the Workspace lock."""

import fcntl
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from dokimos.core import SettingsError
from dokimos.core.files import ACTIVE_RUN_PREFIX, safe_file
from dokimos.core.report._env import ReportEnv


@contextmanager
def run_lock(env: ReportEnv) -> Iterator[Path]:
    fd = os.open(env.workspace, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield env.runs
    finally:
        os.close(fd)


@contextmanager
def activate(run: str, env: ReportEnv) -> Iterator[None]:
    with run_lock(env) as folder:
        marker = folder / (ACTIVE_RUN_PREFIX + run)
        try:
            fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
            created = True
        except FileExistsError:
            if marker.is_symlink() or not marker.is_file():
                raise PermissionError from None
            created = False
        try:
            yield
        except SettingsError:
            if created:
                release_marker(marker)
            raise


def release_marker(marker: Path) -> None:
    try:
        info = marker.lstat()
    except FileNotFoundError:
        raise SettingsError("No active run with that ID.") from None
    if not stat.S_ISREG(info.st_mode) or not safe_file(info, limit=0):
        raise PermissionError
    marker.unlink()


def marked_runs(env: ReportEnv) -> list[str]:
    deadline = env.monotonic_ns() + 1_000_000_000
    try:
        entries = os.scandir(env.runs)
    except FileNotFoundError:
        return []
    runs = []
    with entries:
        for entry in entries:
            if env.monotonic_ns() >= deadline:
                raise SettingsError("Run scan timed out. Retry or request a recorded batch.")
            if entry.name.startswith(ACTIVE_RUN_PREFIX):
                runs.append(entry.name.removeprefix(ACTIVE_RUN_PREFIX))
    return runs
