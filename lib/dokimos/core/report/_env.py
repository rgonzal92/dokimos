"""Everything a report reads outside its journal, with real defaults."""

import re
import secrets
import stat
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import msgspec

from dokimos.core.build import running_build
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.files import read_allowlist, safe_file
from dokimos.core.sanitize import private

BATCH_PREFIX = "b."
BATCH_ID = re.compile(r"b\.[0-9a-f]{12}\.(.+)")
HEX16 = re.compile("[0-9a-f]{16}")
_RUNS = Path(".dokimos/runs")


def printable(text: str) -> bool:
    return bool(text.strip()) and text.isprintable()


def short_label(value: str, pattern: str = r"[\w ./-]{1,80}") -> bool:
    return bool(re.fullmatch(pattern, value)) and not private(value) and value == " ".join(value.split())


def run_of(ref: str) -> str:
    """Return the run that a batch ID belongs to. A run ID stands for itself."""
    batch = BATCH_ID.fullmatch(ref)
    return batch[1] if batch else ref


class ReportEnv(msgspec.Struct, frozen=True):
    """Point `runs_dir` at an archive to read its runs. An archive never accepts new records."""

    workspace: Path = Path()
    runs_dir: Path | None = None
    private: bool = True
    config: Callable[[Path], WorkspaceConfig] = load_config
    build: Callable[[], str] = running_build
    now_ns: Callable[[], int] = time.time_ns
    monotonic_ns: Callable[[], int] = time.monotonic_ns
    effects: Callable[[], set[str]] = partial(read_allowlist, "effects.allow")
    token: Callable[[], str] = partial(secrets.token_hex, 6)

    @property
    def runs(self) -> Path:
        return self.workspace / _RUNS if self.runs_dir is None else self.runs_dir

    def settings(self) -> WorkspaceConfig:
        return self.config(self.workspace / ".dokimos/config.toml")

    def target(self) -> str:
        return self.settings().app.base_url

    def now_ms(self) -> int:
        return self.now_ns() // 1_000_000

    def batch_id(self, run: str) -> str:
        return f"{BATCH_PREFIX}{self.token()}.{run}"

    def image(self, filename: str) -> Path:
        """Locate a recorded screenshot, which an archive keeps beside its journal."""
        if self.runs_dir is None:
            return self.workspace / filename
        saved = Path(filename).relative_to(_RUNS)
        if ".." in saved.parts:
            raise ValueError
        return self.runs_dir / saved

    def image_bytes(self, filename: str) -> int:
        try:
            info = self.image(filename).lstat()
        except (OSError, ValueError):
            return 0
        return info.st_size if stat.S_ISREG(info.st_mode) and safe_file(info, private=self.private) else 0


DEFAULT_ENV = ReportEnv()
