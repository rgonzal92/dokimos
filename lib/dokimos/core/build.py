from functools import cache
from hashlib import sha256
from pathlib import Path


@cache
def running_build() -> str:
    """Retain the build identified when the MCP connection opened."""
    return build_hash()


def build_hash(root: Path | None = None) -> str:
    root = root or Path(__file__).resolve().parents[3]
    digest = sha256()
    files = ["scripts/dokimos", ".mcp.json", "uv.lock", "pyproject.toml"]
    for folder in ("lib", ".claude-plugin", "skills", "hooks"):
        for p in (root / folder).rglob("*"):
            if p.suffix in {".py", ".json", ".toml", ".sql", ".md"} and p.is_file():
                files.append(p.relative_to(root).as_posix())
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + sha256((root / name).read_bytes()).digest())
    return digest.hexdigest()
