from hashlib import sha256
from pathlib import Path

from dokimos import __version__


def _build_hash(root: Path | None = None) -> str:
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


def build_info(root: Path | None = None) -> str:
    capabilities = (
        "act=field_state,snapshot,snapshot_id map=query"
        " snapshot=scope,cursor,max_lines,find,info_only,snapshot_id"
    )
    return f"Dokimos {__version__} build={_build_hash(root)} {capabilities}"
