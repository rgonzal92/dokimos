"""Keep numeric test measurements separate from the browser's data and pytest output."""

import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def record(event: str, **metrics: float) -> None:
    line = " ".join([event, *(f"{key}={value:.5g}" for key, value in metrics.items())])
    print(line)
    if path := os.environ.get("DOKIMOS_TEST_METRICS"):
        with Path(path).open("a") as stream:
            stream.write(line + "\n")


def _grew(start: os.stat_result | None, end: os.stat_result | None) -> int:
    # A missing, replaced or truncated log cannot tell us whether Chrome appended a write.
    if start is None or end is None or not os.path.samestat(start, end) or end.st_size < start.st_size:
        return -1
    return int(end.st_size > start.st_size)


class ProfileProbe:
    """Observe a disposable test profile. Only the browser readback decides persistence."""

    def __init__(self, profile: Path) -> None:
        self.matches: list[bool] = []
        self._default = profile / "Default"
        self._baseline: os.stat_result | None = None

    def _log(self) -> os.stat_result | None:
        directory = self._default / "Local Storage/leveldb"
        try:
            if directory.resolve(strict=True) != directory:
                return None
            # Only compare a single active log. Never open the database or read its contents.
            (log,) = directory.glob("*.log")
            info = log.lstat()
            return info if stat.S_ISREG(info.st_mode) else None
        except (OSError, RuntimeError, ValueError):
            return None

    def _normal_exit(self) -> int:
        prefs = self._default / "Preferences"
        try:
            if prefs.resolve(strict=True) == prefs and stat.S_ISREG(prefs.lstat().st_mode):
                match json.loads(prefs.read_bytes()):
                    case {"profile": {"exit_type": "Normal"}}:
                        return 1
                    case {"profile": {"exit_type": "Crashed"}}:
                        return 0
        except (OSError, RuntimeError, ValueError):
            pass
        return -1

    def before_write(self) -> None:
        self._baseline = self._log()

    @contextmanager
    def measure_close(self, checkpoint: str) -> Iterator[None]:
        before = self._log()
        yield
        # Measure before relaunch can change the log or overwrite the exit status.
        record(
            checkpoint + "_storage",
            grew_before_close=_grew(self._baseline, before),
            grew_during_close=_grew(before, self._log()),
            normal_exit=self._normal_exit(),
        )
