import json
import os
import stat
from collections.abc import Callable, Iterator
from functools import cache, lru_cache
from hashlib import sha256
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[3]


@cache
def running_build() -> str:
    """Retain the build identified when the MCP connection opened."""
    return build_hash()


def source_walk(
    folder: Path, on_error: Callable[[OSError], None] | None = None
) -> Iterator[tuple[Path, list[str]]]:
    for directory, children, names in os.walk(folder, onerror=on_error):
        if "__pycache__" in children:
            children.remove("__pycache__")
        yield Path(directory), names


def build_hash(root: Path | None = None) -> str:
    root = root or PLUGIN_ROOT

    def fail(error: OSError) -> None:
        if isinstance(error, FileNotFoundError) and error.filename and Path(error.filename).parent == root:
            return
        raise OSError("Incomplete plugin inventory") from error

    files = ["scripts/dokimos", ".mcp.json", "uv.lock", "pyproject.toml"]
    if (root / "src").exists() or (root / "package.json").exists():
        files.extend(json.loads((root / "src/core/inventory.json").read_text()))
    for folder in ("lib", ".claude-plugin", "skills", "hooks", "src"):
        for directory, names in source_walk(root / folder, fail):
            prefix = directory.relative_to(root).as_posix()
            files.extend(
                f"{prefix}/{name}"
                for name in names
                if prefix == "lib/dokimos/axe"
                or name.endswith((".py", ".json", ".toml", ".sql", ".md", ".ts"))
            )
    inventory = []
    for name in sorted(files):
        info = (root / name).lstat()
        if not stat.S_ISREG(info.st_mode):
            raise OSError("Expected a regular plugin file")
        inventory.append((name, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return _digest(root, tuple(inventory))


@lru_cache(maxsize=1)
def _digest(root: Path, inventory: tuple[tuple[str, int, int, int, int, int], ...]) -> str:
    digest = sha256()
    for name, *_ in inventory:
        digest.update(name.encode() + b"\0" + sha256((root / name).read_bytes()).digest())
    return digest.hexdigest()
