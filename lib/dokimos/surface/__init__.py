from pathlib import Path

from dokimos import __version__
from dokimos.core.build import build_hash, running_build


def build_info(root: Path | None = None) -> str:
    capabilities = (
        "act=field_state,snapshot,snapshot_id map=query"
        " snapshot=scope,cursor,max_lines,find,info_only,snapshot_id"
    )
    build = running_build() if root is None else build_hash(root)
    return f"Dokimos {__version__} build={build} {capabilities}"
