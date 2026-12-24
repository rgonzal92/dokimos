"""Verified local file reads and private personal storage under ~/.local/share/dokimos."""

import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import msgspec

ACTIVE_RUN_PREFIX = ".active-"
MAX_RUN = 4 * 1024 * 1024
_GRANT = re.compile("[0-9a-f]{64}")


def personal_storage(*, create: bool = False) -> Path:
    home = Path.home()
    root = home / ".local/share/dokimos"
    if not home.is_absolute() or ".." in home.parts or root.is_relative_to(Path.cwd()):
        raise ValueError("Keep private Dokimos data outside the application.")
    for part in reversed(root.parents):
        if create and part.is_relative_to(home) and part != home:
            part.mkdir(mode=0o700, exist_ok=True)
        info = part.lstat()
        sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX and part in home.parents
        unsafe = info.st_mode & 0o022 and not sticky
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()) or unsafe:
            raise ValueError(f"Unsafe private directory component: {part.name}")
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if info.st_uid != os.getuid() or info.st_mode != stat.S_IFDIR | 0o700:
        raise PermissionError(f"Unsafe ownership, type or permissions on {root.name}")
    return root


@contextmanager
def regular_file(path: Path) -> Iterator[int]:
    """Resolve each component from its open parent and never follow links."""
    path = path.absolute()
    if ".." in path.parts:
        raise ValueError("Use a direct path.")
    fd = os.open(path.anchor, os.O_DIRECTORY)
    try:
        for i, part in enumerate(path.parts[1:], start=1):
            parent = fd
            flags = os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY
            if i < len(path.parts) - 1:
                flags |= os.O_DIRECTORY
            fd = os.open(part, flags, dir_fd=parent)
            os.close(parent)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Expected a regular file.")
        yield fd
    finally:
        os.close(fd)


def safe_file(info: os.stat_result, *, private: bool = True, limit: int | None = None) -> bool:
    bad_mode = stat.S_IMODE(info.st_mode) != 0o600 if private else bool(info.st_mode & 0o022)
    return (
        info.st_uid == os.getuid()
        and info.st_nlink == 1
        and not bad_mode
        and (limit is None or info.st_size <= limit)
    )


def read_regular(path: Path, *, limit: int, private: bool = True) -> bytes:
    """Read a bounded regular file after verifying ownership, hard-link count and mode."""
    with regular_file(path) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
        if not safe_file(os.fstat(fd), private=private, limit=limit):
            raise PermissionError(f"Unsafe ownership, type or permissions on {path.name}")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise PermissionError(f"Oversize {path.name}")
        return data


def read_allowlist(name: str, *, create_dir: bool = False) -> set[str]:
    """Read an owner-only 0600 SHA-256 allowlist under personal_storage()."""
    data = read_regular(personal_storage(create=create_dir) / name, limit=65536)
    lines = data.decode("ascii").splitlines() if data.isascii() else None
    if lines is None or any(not _GRANT.fullmatch(line) for line in lines):
        raise ValueError(f"Invalid {name}. Use one SHA-256 per line.")
    return set(lines)


def require_approval(identity: tuple[object, ...], description: str) -> None:
    """Require a personal counted.allow grant for this exact control in this project (ADR-0006)."""
    key = sha256(msgspec.json.encode((str(Path.cwd()), identity))).hexdigest()
    try:
        grants = read_allowlist("counted.allow", create_dir=True)
    except FileNotFoundError:
        grants = set()
    except OSError as exc:
        raise ValueError("Use an owner-only regular counted.allow file (chmod 0600).") from exc
    if key not in grants:
        raise ValueError(f"Personal approval required for {description}: {key}")
