"""Everything a report reads outside its journal, with real defaults."""

import re
import secrets
import time
import zlib
from collections.abc import Callable, Iterator
from functools import partial
from hashlib import sha256
from pathlib import Path

import msgspec

from dokimos.core import SettingsError
from dokimos.core.build import running_build
from dokimos.core.config import InvalidApplicationRevision, WorkspaceConfig, load_config
from dokimos.core.files import read_allowlist, read_regular
from dokimos.core.sanitize import private

BATCH_PREFIX = "b."
BATCH_ID = re.compile(r"b\.[0-9a-f]{12}\.(.+)")
HEX16 = re.compile("[0-9a-f]{16}")
LIMIT = 65536
IMAGE_LIMIT = 64 * 1024 * 1024
READ_ONLY = {"goto", "wait", "check", "scroll", "field_state"}
BACKGROUND = {"unassigned_graphql", "unassigned_http", "unassigned_console", "unassigned_page"}
INCOMPLETE = {"graphql_incomplete", "frame_load_incomplete"}
READ_RECOVERY = {
    "auth_navigation",
    "read_interrupted",
    "auth_read",
    "wait_timeout",
    "cropped",
    "partial_check_failed",
}
RECOVERABLE = READ_RECOVERY | {"preflight"}
BATCH_SUPPLIED = ("batch", "build", "environment", "components", "grants", "revision_unconfigured")
_RUNS = Path(".dokimos/runs")


class ReadOnlyAttempt(ValueError):
    """A refused write in an Attempt that may only read. Nothing is recorded, so its batch stays usable."""

    def __init__(self) -> None:
        super().__init__(
            "Write refused in a read-only Attempt. Nothing ran. "
            "Use goto, wait, check, scroll or field_state. For a navigation batch, verify the bound control."
        )


def printable(text: str) -> bool:
    return bool(text.strip()) and text.isprintable()


def unique(items: list[str], field: str) -> set[str]:
    if len(set(items)) != len(items) or not all(map(printable, items)):
        raise SettingsError(f"Use distinct, nonblank, printable entries in {field}.")
    return set(items)


def short_label(value: str, pattern: str = r"[\w ./-]{1,80}") -> bool:
    return bool(re.fullmatch(pattern, value)) and not private(value) and value == " ".join(value.split())


def run_of(ref: str) -> str:
    """Return the run that a batch ID belongs to. A run ID stands for itself."""
    batch = BATCH_ID.fullmatch(ref)
    return batch[1] if batch else ref


def _png_layout(data: bytes) -> tuple[int, int]:
    if not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        raise ValueError
    width, height = int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
    depth, color, compression, filtering, interlace = data[24:29]
    if not width or not height or compression or filtering or interlace:
        raise ValueError
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color)
    if not channels or depth not in ((1, 2, 4, 8, 16) if color == 0 else (8, 16)):
        raise ValueError
    row_size = 1 + (width * channels * depth + 7) // 8
    if row_size * height > 256 * 1024 * 1024:
        raise ValueError
    return row_size, row_size * height


def _png_chunks(data: bytes) -> Iterator[tuple[bytes, int, int]]:
    view, offset = memoryview(data), 8
    for _ in range(16_384):
        size = int.from_bytes(data[offset : offset + 4])
        kind = data[offset + 4 : offset + 8]
        end = offset + 8 + size
        if end + 4 > len(data) or (kind == b"IHDR" and offset != 8):
            raise ValueError
        if zlib.crc32(view[offset + 4 : end]) != int.from_bytes(data[end : end + 4]):
            raise ValueError
        if kind == b"IEND":
            if size or end + 4 != len(data):
                raise ValueError
            return
        yield kind, offset + 8, end
        offset = end + 4
    raise ValueError


def _png_blocks(data: bytes) -> Iterator[bytes]:
    block_size = 64 * 1024
    palette_allowed = data[25] in (2, 6)
    seen_pixels = False
    previous = b""
    for kind, begin, end in _png_chunks(data):
        if kind == b"IDAT":
            if seen_pixels and previous != b"IDAT":
                raise ValueError
            seen_pixels = True
            for start in range(begin, end, block_size):
                yield data[start : min(start + block_size, end)]
        elif kind == b"PLTE":
            size = end - begin
            if not palette_allowed or seen_pixels or not 3 <= size <= 768 or size % 3:
                raise ValueError
            palette_allowed = False
        elif kind != b"IHDR" and not (kind.isalpha() and kind[:1].islower()):
            raise ValueError
        previous = kind


def read_png(path: Path, *, private: bool, limit: int = IMAGE_LIMIT) -> bytes:
    try:
        if path.suffix != ".png":
            raise ValueError
        data = read_regular(path, limit=limit, private=private)
        row_size, expected = _png_layout(data)
        stream, expanded = zlib.decompressobj(), 0
        for block in _png_blocks(data):
            while block:
                pixels = stream.decompress(block, 1024 * 1024)
                filters = pixels[-expanded % row_size :: row_size]
                expanded += len(pixels)
                if expanded > expected or stream.unused_data or max(filters, default=0) > 4:
                    raise ValueError
                block = stream.unconsumed_tail
        if expanded != expected or not stream.eof:
            raise ValueError
    except (ValueError, zlib.error):
        raise ValueError("Invalid screenshot.") from None
    return data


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
    _images: dict[Path, tuple[int, str]] | None = None

    def history_page(self) -> "ReportEnv":
        return msgspec.structs.replace(self, _images={})

    @property
    def runs(self) -> Path:
        return self.workspace / _RUNS if self.runs_dir is None else self.runs_dir

    def settings(self) -> WorkspaceConfig:
        return self.config(self.workspace / ".dokimos/config.toml")

    def optional_revision(self) -> str:
        try:
            return self.settings().app.revision
        except InvalidApplicationRevision:
            raise
        except (OSError, ValueError):
            return ""

    def target(self) -> str:
        return self.settings().app.base_url

    def now_ms(self) -> int:
        return self.now_ns() // 1_000_000

    def batch_id(self, run: str) -> str:
        return f"{BATCH_PREFIX}{self.token()}.{run}"

    def image(self, filename: str) -> Path:
        """Locate a recorded screenshot, which an archive keeps beside its journal."""
        saved = Path(filename).relative_to(_RUNS)
        if ".." in saved.parts:
            raise ValueError
        return self.runs / saved

    def image_info(self, path: Path, limit: int) -> tuple[int, str]:
        if self._images is not None and path in self._images:
            size, digest = self._images[path]
            if not size or size > limit:
                raise ValueError("Invalid screenshot.")
            return size, digest
        try:
            data = read_png(path, private=self.private, limit=limit)
        except (OSError, ValueError):
            if self._images is not None and limit == IMAGE_LIMIT:
                self._images[path] = (0, "")
            raise
        info = len(data), sha256(data).hexdigest()
        if self._images is not None:
            self._images[path] = info
        return info

    def image_bytes(self, filename: str) -> int:
        try:
            path = self.image(filename)
            if self._images is None:
                return len(read_png(path, private=self.private))
            return self.image_info(path, IMAGE_LIMIT)[0]
        except (OSError, ValueError):
            return 0


DEFAULT_ENV = ReportEnv()
