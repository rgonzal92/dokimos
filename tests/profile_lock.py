"""Simulate Chrome's Saved Profile lock in temporary test profiles."""

import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def simulated_lock(profile: Path, target: str | None) -> Iterator[Path]:
    marker = profile / "SingletonLock"
    with TemporaryDirectory(dir=profile) as folder:
        # Keep a hard link so a replacement cannot reuse our inode.
        original = Path(folder) / "original"
        if target is None:
            original.write_text("private")
        else:
            original.symlink_to(target)
        os.link(original, marker, follow_symlinks=False)
        try:
            yield marker
        finally:
            with suppress(FileNotFoundError):
                if os.path.samestat(original.lstat(), marker.lstat()):
                    marker.unlink()
