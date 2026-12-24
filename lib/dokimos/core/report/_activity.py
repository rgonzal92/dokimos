"""Coordinate active runs and unrecorded actions under the Workspace lock."""

import fcntl
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

from dokimos.core import SettingsError
from dokimos.core.files import safe_file
from dokimos.core.report._env import ReportEnv

ACTIVE = ".active-"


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
        marker = folder / (ACTIVE + run)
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


def marked_runs(folder: Path) -> list[str]:
    try:
        with os.scandir(folder) as entries:
            runs = [e.name.removeprefix(ACTIVE) for e in islice(entries, 4096) if e.name.startswith(ACTIVE)]
            if next(entries, None):
                raise SettingsError("Run scan incomplete. Check the runs folder before acting.")
            return runs
    except FileNotFoundError:
        return []
