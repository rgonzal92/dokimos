"""Read-only source discovery and history through Git."""

import os
import shutil
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

from dokimos.core import SettingsError
from dokimos.core.config import Repo

type GitRunner = Callable[..., str | None]


class GitListingError(SettingsError):
    """Source discovery could not respect Git exclusions."""


def roots(repos: tuple[Repo, ...]) -> dict[Repo, tuple[Path, tuple[int, int] | None]]:
    result = {}
    for repo in repos:
        root = Path(repo.root).expanduser().resolve()
        identity = None
        try:
            info = root.stat()
            if stat.S_ISDIR(info.st_mode) and os.access(root, os.R_OK | os.X_OK):
                identity = (info.st_dev, info.st_ino)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            pass
        result[repo] = root, identity
    return result


def git(root: Path, *args: str) -> str | None:
    exe = shutil.which("git")
    if exe:
        try:
            result = subprocess.run(  # noqa: S603 - callers supply fixed read-only Git operations
                [exe, *args], cwd=root, capture_output=True, timeout=15, encoding="utf-8", errors="replace"
            )
            if not result.returncode:
                return result.stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def _outside_git(root: Path) -> bool:
    if "GIT_DIR" in os.environ or "GIT_WORK_TREE" in os.environ:
        return False
    for folder in (root, *root.parents):
        try:
            (folder / ".git").lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return False
        return False
    return True


def inputs(root: Path, run_git: GitRunner, *, known_git: bool = False) -> str | None:
    raw = run_git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
    if raw is None and (known_git or not _outside_git(root)):
        raise GitListingError(
            "Map refresh failed. Git could not list files. Check repository access, then retry map sync."
        )
    return raw
