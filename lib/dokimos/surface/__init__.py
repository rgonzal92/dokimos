from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from dokimos import __version__
from dokimos.core.build import build_hash, running_build

if TYPE_CHECKING:
    from dokimos.core.config import WorkspaceConfig

CAPABILITIES = (
    "act=field_state,check,scroll,snapshot,snapshot_id,scope,find,hover,back,reload,burst map=query"
    " snapshot=scope,cursor,max_lines,find,info_only,snapshot_id"
)


def browser_settings(cfg: WorkspaceConfig | None) -> str:
    if cfg is None:
        return "mode=unknown approval=unknown"
    if cfg.browser.shared:
        return "mode=shared approval=none"
    approval = "none"
    if cfg.standing_approval:
        import msgspec

        from dokimos.core.sanitize import evidence_text

        raw = msgspec.json.encode(cfg.standing_approval).decode()
        approval = raw if len(raw) <= 180 and evidence_text(raw) == raw else "withheld"
    return f"mode=default approval={approval}"


def build_info(root: Path | None = None) -> str:
    build = running_build() if root is None else build_hash(root)
    return f"Dokimos {__version__} build={build} {CAPABILITIES}"
