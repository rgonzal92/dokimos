"""Answer each Map Lookup the same way for the CLI and the MCP map_query tool."""

import sqlite3
import time
from pathlib import Path
from typing import Literal, NamedTuple

from dokimos.core.models import MapQuery


class Answer(NamedTuple):
    text: str
    outcome: Literal["ok", "invalid", "failed"]


type _Kind = Literal["phrase", "setting", "criterion"]
_TASKS = {"find": "Find", "trace": "Trace", "impact": "Impact analysis", "unresolved": "Warning lookup"}


def _invalid(query: MapQuery, repo_count: int) -> str | None:
    from dokimos.store.codemap_store import REASONS

    q = query
    if q.mode == "unresolved":
        if q.source is None or not 1 <= q.source <= repo_count:
            return f"Use a source from 1 to {repo_count}."
        if not q.files and (q.details or q.reason is not None or q.after is not None):
            return "Use details, reason and after only with files."
        if q.reason is not None and q.reason not in REASONS:
            return "Use an exact reason label from the saved warning counts."
        if q.top != 10 or any(
            v is not None for v in (q.target, q.focus, q.gaps, q.setting, q.criterion, q.cite, q.page)
        ):
            return "Unresolved takes only source, files, details, reason and after."
        return None
    if q.source is not None or q.reason is not None or q.after is not None or q.files or q.details:
        return f"{q.mode.capitalize()} takes no source, files, details, reason or after."
    if q.mode == "trace":
        if (
            q.top != 10
            or sum(bool(v) for v in (q.target, q.setting, q.criterion, q.cite)) != 1
            or (q.focus is not None and (not q.target or not q.focus))
            or (q.gaps is not None and bool(q.cite))
            or (q.page is not None and (not q.cite or q.page < 1))
        ):
            return "Select one trace target. Use focus with a route or page with cite."
        return None
    others = (q.focus, q.setting, q.criterion, q.cite, q.page)
    if q.mode == "find":
        if not q.target or q.top != 10 or any(v is not None for v in others):
            return "Find needs a target and takes only gaps."
        return None
    if not q.target or q.top < 1 or any(v is not None for v in (*others, q.gaps)):
        return "Impact needs a target and a positive top, and takes nothing else."
    return None


def lookup(database: Path, query: MapQuery, started: float | None = None) -> Answer:
    """Check the workspace and options, then answer from the saved map without writing to it."""
    started = time.monotonic() if started is None else started
    config_path = database.parent / "config.toml"
    if database.parent.is_symlink() or database.is_symlink() or config_path.is_symlink():
        return Answer("Use a local workspace without symbolic links.", "failed")
    if not config_path.is_file():
        return Answer("Run /dokimos:setup or use the launcher with 'init' first.", "failed")

    from dokimos.codemap.trace import Budget, explain, proof
    from dokimos.core import SettingsError
    from dokimos.core.config import load_config
    from dokimos.store import db
    from dokimos.store.codemap_store import MapRefreshRequired
    from dokimos.surface.map_report import impact_report, unresolved_report

    q = query
    try:
        cfg = load_config(config_path)
        if not cfg.repos:
            return Answer("Configure source repositories before using the map.", "failed")
        if invalid := _invalid(q, len(cfg.repos)):
            return Answer(invalid, "invalid")
        if not database.is_file():
            return Answer("No saved map. Run /dokimos:map first.", "failed")
        if q.mode == "impact":
            with db.snapshot(database, seconds=1.0) as conn:
                return Answer(impact_report(conn, cfg, q.target or "", q.top), "ok")
        if q.mode == "unresolved":
            with db.snapshot(database) as conn:
                text = unresolved_report(conn, cfg, q.source or 1, q.files, q.reason, q.after, q.details)
                return Answer(text, "ok")
        budget = Budget(started=started)
        with db.snapshot(database, seconds=1.0 if q.gaps else 0.25) as conn:
            if q.cite:
                text = proof(conn, cfg, q.cite, page=q.page or 1, budget=budget)
            elif q.mode == "find" or not q.target:
                kind: _Kind = "phrase" if q.mode == "find" else "criterion" if q.criterion else "setting"
                subject = q.target if q.mode == "find" else q.criterion or q.setting
                text = explain(conn, cfg, subject or "", kind=kind, cursor=q.gaps, budget=budget)
            else:
                text = explain(conn, cfg, q.target, focus=q.focus, cursor=q.gaps, budget=budget)
            return Answer(text, "ok")
    except SettingsError as exc:
        return Answer(str(exc), "failed")
    except MapRefreshRequired:
        return Answer("Map extraction changed. Run /dokimos:map (map sync) before lookup.", "failed")
    except (OSError, sqlite3.Error, ValueError) as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            return Answer(f"{_TASKS[q.mode]} timed out. No results returned.", "failed")
        return Answer(
            "Check map inputs, permissions and citations. Refresh with /dokimos:map (map sync). "
            "Use map sync --full to rebuild missing indexes.",
            "failed",
        )
