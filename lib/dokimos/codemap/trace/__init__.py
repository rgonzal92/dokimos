"""Read-only Source Map explanations and proofs. Never derive intent from an implementation."""

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from dokimos.codemap.trace._explain import Run, lookup, proof_lines, subject
from dokimos.codemap.trace._format import DEFAULT_BUDGET, Budget, format_reply
from dokimos.codemap.trace._graph import Graph, Partial
from dokimos.core.config import WorkspaceConfig
from dokimos.store import codemap_store as store
from dokimos.store import db, evidence

__all__ = ["DEFAULT_BUDGET", "Budget", "explain", "proof"]


def _open_graph(conn: sqlite3.Connection, cfg: WorkspaceConfig, run: Run, *, compress: bool) -> Graph:
    generation, roots = store.check_workspace(conn, cfg)
    if any(not p.is_dir() for p in roots.values()):
        run.add_gap("Historical only. Source offline.", tier=1, flag="offline")
    if store.has_knowledge_gaps(conn):
        run.add_gap("Missing or stale evidence input. Check declarations.", flag="stale")
    run.entries, entry_gaps = evidence.read_entries(
        conn,
        roots,
        cfg.knowledge,
        {repo.id: Path(repo.root).expanduser() for repo in cfg.repos},
    )
    for gap in entry_gaps:
        run.add_gap(gap.text, tier=1 if gap.flag == "withheld" else 2, flag=gap.flag)
    return Graph(
        conn,
        generation,
        max_nodes=run.budget.max_nodes,
        max_links=run.budget.max_links,
        check=run.check,
        compress=compress,
    )


def _execute(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    *,
    budget: Budget,
    cursor: str | None,
    scope_parts: tuple[object, ...] | None,
    compress: bool,
    action: Callable[[Run, Graph], tuple[list[str], bool]],
) -> str:
    run = Run(budget, continuing=bool(cursor))
    g: Graph | None = None
    stop = ""
    scope = ""
    try:
        g = _open_graph(conn, cfg, run, compress=compress)
        if scope_parts is not None:
            scope = g.generation[:12] + db.fingerprint(g.generation, *scope_parts)
        run.check()
        lines, short = action(run, g)
        run.check()
        return format_reply(
            lines, run.gaps.values(), run.started, run.clock, short, scope=scope, cursor=cursor
        )
    except Partial as exc:
        stop = str(exc)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            stop = "database time limit"
        else:
            raise
    if g:
        run.note_unavailable(g, set(g.nodes) - g.headers)
        if g.contested or any(g.alternatives.values()):
            run.add_gap("ambiguous bindings", flag="ambiguous")
    stage = run.stage if g else "workspace checks (state unknown)"
    return format_reply(
        run.kept if g else [],
        run.gaps.values(),
        run.started,
        run.clock,
        not g or len(run.kept) <= 1,
        f"partial: {stage} stopped ({stop}). Remaining dependencies and conflict checks incomplete. "
        "Check a cited location or specify a definition.",
        scope,
        cursor,
        timed_out=stop.endswith(("ms deadline", "database time limit")),
    )


def explain(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    target: str,
    *,
    kind: Literal["route", "phrase", "setting", "criterion"] = "route",
    focus: str | None = None,
    cursor: str | None = None,
    budget: Budget = DEFAULT_BUDGET,
) -> str:
    """Explain a saved route, phrase, setting, or reviewed criterion."""
    if focus is not None and (kind != "route" or not focus):
        raise ValueError("Use --focus with a route")

    def action(run: Run, g: Graph) -> tuple[list[str], bool]:
        if kind in {"route", "phrase"}:
            return lookup(run, g, target, focus, phrase=kind == "phrase")
        return subject(run, g, target, criterion=kind == "criterion"), False

    return _execute(
        conn,
        cfg,
        budget=budget,
        cursor=cursor,
        scope_parts=(kind, target, focus),
        compress=kind in {"route", "phrase"},
        action=action,
    )


def proof(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    citation: str,
    *,
    page: int = 1,
    budget: Budget = DEFAULT_BUDGET,
) -> str:
    """Expand one cited proof page without forwarding-call compression."""
    return _execute(
        conn,
        cfg,
        budget=budget,
        cursor=None,
        scope_parts=None,
        compress=False,
        action=lambda run, g: (proof_lines(run, g, citation, page), False),
    )
