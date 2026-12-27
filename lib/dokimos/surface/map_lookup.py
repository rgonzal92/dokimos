"""Answer each Map Lookup the same way for the CLI and the MCP map_query tool."""

import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal, NamedTuple

import msgspec

from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.models import MapQuery

REFRESH_REQUIRED = "Map extraction changed. Run /dokimos:map (map sync) before lookup."
CHECK_INPUTS = (
    "Check map inputs, permissions and citations. Refresh with /dokimos:map (map sync). "
    "Use map sync --full to rebuild missing indexes."
)


class Answer(NamedTuple):
    text: str
    outcome: Literal["ok", "invalid", "failed"]
    timed_out: bool = False

    @property
    def usage_outcome(self) -> str:
        return "timeout" if self.timed_out else self.outcome


_TASKS = {
    "context": "Context",
    "find": "Find",
    "trace": "Trace",
    "impact": "Impact analysis",
    "unresolved": "Warning lookup",
}


def _limit_error(q: MapQuery) -> str | None:
    if q.timeout is None and q.max_nodes is None:
        return None
    if q.mode not in ("find", "trace"):
        return "Only find and trace take a timeout or node limit."
    if q.timeout is not None and not 0.25 <= q.timeout <= 5.0:
        return "Use a timeout from 0.25 to 5.0 seconds."
    if q.max_nodes is not None and not 100 <= q.max_nodes <= 50000:
        return "Use a node limit from 100 to 50000."
    return None


def _unresolved_error(q: MapQuery, repo_count: int) -> str | None:
    from dokimos.store.codemap_store import REASONS

    if q.source is None or not 1 <= q.source <= repo_count:
        return f"Use a source from 1 to {repo_count}."
    if not q.files and (q.details or q.reason is not None or q.after is not None):
        return "Use details, reason and after only with files."
    if q.reason is not None and q.reason not in REASONS:
        return "Use an exact reason label from the saved warning counts."
    if msgspec.structs.replace(
        q, source=None, files=False, details=False, reason=None, after=None
    ) != MapQuery("unresolved"):
        return "Unresolved takes only source, files, details, reason and after."
    return None


def _invalid(q: MapQuery, repo_count: int) -> str | None:
    if q.mode == "unresolved":
        return _unresolved_error(q, repo_count)
    if q.mode == "context":
        from dokimos.codemap.sync import SUFFIXES

        target = q.target or ""
        parts = target.replace(":", "/").split("/")
        file = Path(target).suffix in SUFFIXES and not {"", ".", ".."}.intersection(parts)
        symbol = all(part.replace("$", "_").isidentifier() for part in target.split("."))
        route = target.startswith("/")
        allowed = MapQuery("context", target=target, details=route and q.details)
        if not (route or symbol or file) or q != allowed:
            return "Context needs only a route, symbol or file. Use the launcher for tickets or changes."
        return None
    if q.mode == "impact":
        if (
            not (q.target or "").strip()
            or q.top < 1
            or q != MapQuery("impact", target=q.target, top=q.top, after=q.after)
        ):
            return "Impact needs a target and a positive top. Only after is optional."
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
    allowed = MapQuery("find", target=q.target, gaps=q.gaps, timeout=q.timeout, max_nodes=q.max_nodes)
    if not q.target or q != allowed:
        return "Find needs a target and takes only gaps, a timeout and a node limit."
    return None


def lookup(
    database: Path,
    query: MapQuery,
    started: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Answer:
    """Check the workspace and options, then answer from the saved map without writing to it."""
    started = clock() if started is None else started
    config_path = database.parent / "config.toml"
    if database.parent.is_symlink() or database.is_symlink() or config_path.is_symlink():
        return Answer("Use a local workspace without symbolic links.", "failed")
    if not config_path.is_file():
        return Answer("Run /dokimos:setup or use the launcher with 'init' first.", "failed")

    from dokimos.core import SettingsError
    from dokimos.store import db
    from dokimos.store.codemap_store import MapRefreshRequired

    try:
        cfg = load_config(config_path)
        if not cfg.repos:
            return Answer("Configure source repositories before using the map.", "failed")
        if invalid := _limit_error(query) or _invalid(query, len(cfg.repos)):
            return Answer(invalid, "invalid")
        if not database.is_file():
            return Answer("No saved map. Run /dokimos:map first.", "failed")
        seconds = 1.0 if query.mode in ("context", "impact") or query.gaps else 0.25
        seconds = max(seconds, query.timeout or 0)
        with db.snapshot(database, seconds=seconds, clock=clock) as conn:
            return _read(conn, cfg, query, seconds, started, clock)
    except SettingsError as exc:
        return Answer(str(exc), "failed")
    except MapRefreshRequired:
        return Answer(REFRESH_REQUIRED, "failed")
    except (OSError, sqlite3.Error, ValueError) as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            return Answer(
                f"Gap: {_TASKS[query.mode]} timed out. No results returned. Remaining unknown.",
                "failed",
                True,
            )
        return Answer(CHECK_INPUTS, "failed")


def _read(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    q: MapQuery,
    seconds: float,
    started: float,
    clock: Callable[[], float],
) -> Answer:
    from dokimos.surface.map_report import impact_report, unresolved_report

    if q.mode == "context":
        if q.details:
            from dokimos.core.obligations import InventoryLimits, render_inventory
            from dokimos.store.codemap_store import DossierQuery, read_dossier

            limits = InventoryLimits(details=True)
            query = DossierQuery([q.target or ""], pages=1, packet=False, inventory=limits)
            return Answer(render_inventory(read_dossier(conn, cfg, query).inventory), "ok")
        from dokimos.surface.context_packet import saved_context

        return Answer(saved_context(conn, cfg, q.target or ""), "ok")
    if q.mode == "impact":
        return Answer(impact_report(conn, cfg, (q.target or "").strip(), q.top, q.after), "ok")
    if q.mode == "unresolved":
        from dokimos.core.sanitize import fence
        from dokimos.store.codemap_store import source_gaps

        report = unresolved_report(conn, cfg, q)
        gap = source_gaps(conn, cfg).get(q.source or 1)
        return Answer(fence("Gap: " + gap) if gap else report, "ok")

    return _trace(conn, cfg, q, seconds, started, clock)


def _trace(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    q: MapQuery,
    seconds: float,
    started: float,
    clock: Callable[[], float],
) -> Answer:
    from dokimos.codemap.trace import DEFAULT_BUDGET, Budget, TraceQuery, explain, proof

    timed_out = False

    def on_timeout() -> None:
        nonlocal timed_out
        timed_out = True

    nodes = q.max_nodes or DEFAULT_BUDGET.max_nodes
    budget = Budget(
        timeout=seconds if q.timeout else None,
        max_nodes=nodes,
        max_links=max(DEFAULT_BUDGET.max_links, nodes * 4),
        started=started,
        clock=clock,
        on_timeout=on_timeout,
    )
    if q.cite:
        text = proof(conn, cfg, q.cite, page=q.page or 1, budget=budget)
        return Answer(text, "ok", timed_out)
    trace = TraceQuery(
        q.target or q.criterion or q.setting or "",
        "phrase" if q.mode == "find" else "criterion" if q.criterion else "setting" if q.setting else "route",
        q.focus,
        q.gaps,
    )
    text = explain(conn, cfg, trace, budget=budget)
    return Answer(text, "ok", timed_out)
