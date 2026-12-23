"""Read-only Source Map explanations and proofs. Never derive intent from an implementation."""

import sqlite3
from collections.abc import Callable
from typing import Literal

import msgspec

from dokimos.codemap import map_metadata
from dokimos.codemap.trace._format import DEFAULT_BUDGET, Budget, Stop, format_reply
from dokimos.codemap.trace._lookup import criterion, phrase, proof_lines, route, subject
from dokimos.codemap.trace._run import Run
from dokimos.core.config import WorkspaceConfig
from dokimos.store import db
from dokimos.store.codemap_store import Partial, SourceGraph

__all__ = ["DEFAULT_BUDGET", "Budget", "TraceQuery", "explain", "proof"]


class TraceQuery(msgspec.Struct, frozen=True):
    """One Trace or Find request. Only a route can focus on one definition below it."""

    target: str
    kind: Literal["route", "phrase", "setting", "criterion"] = "route"
    focus: str | None = None
    cursor: str | None = None

    def __post_init__(self) -> None:
        if self.focus is not None and (self.kind != "route" or not self.focus):
            raise ValueError("Use --focus with a route")


def _stopped(run: Run, g: SourceGraph | None, limit: str) -> Stop:
    """Say which limit ended the lookup and how far it got."""
    visited = 0
    if g:
        loaded = set(g.nodes) - g.headers
        visited = max(g.reached, len(loaded))
        run.note_unavailable(g, loaded)
        if g.contested or any(g.alternatives.values()):
            run.add_gap("ambiguous bindings", flag="ambiguous")
    stage = run.stage if g else "workspace checks (state unknown)"
    return Stop(
        f"Gap: partial: {stage} stopped ({limit}). Paths remaining unknown and conflict checks incomplete. "
        "Check a cited location or specify a definition.",
        f" Nodes visited: {visited}. Elapsed: {run.elapsed_ms()} ms.",
        limit.endswith(("ms deadline", "database time limit")),
    )


def _execute(
    run: Run, action: Callable[[SourceGraph], tuple[list[str], bool]], query: TraceQuery | None = None
) -> str:
    g: SourceGraph | None = None
    stop = Stop()
    scope = ""

    def reply(result: tuple[list[str], bool]) -> str:
        cursor = query.cursor if query else None
        body = format_reply(result, run.gaps.values(), stop, scope, cursor, run.budget.options())
        usage = f"bytes={len(body.encode())} ms={run.elapsed_ms()}"
        return f"{body}\nmap saved freshness=unchecked {usage} {map_metadata(run.saved)}"

    try:
        g = run.open(compress=query is not None and query.kind in {"route", "phrase"})
        if query is not None:
            helpers = run.cfg.map.permission_helpers
            parts = (query.kind, query.target, query.focus, helpers)
            scope = g.generation[:12] + db.fingerprint(g.generation, *parts)
        run.check()
        result = action(g)
        run.check()
        return reply(result)
    except Partial as exc:
        limit = str(exc)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
            raise
        limit = "database time limit"
    stop = _stopped(run, g, limit)
    if stop.timed_out and run.budget.on_timeout:
        run.budget.on_timeout()
    return reply((run.kept if g else [], not g or len(run.kept) <= 1))


def explain(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    query: str | TraceQuery,
    *,
    budget: Budget = DEFAULT_BUDGET,
) -> str:
    """Explain a saved route, phrase, setting, or reviewed criterion."""
    q = TraceQuery(query) if isinstance(query, str) else query
    run = Run(conn, cfg, budget, continuing=bool(q.cursor))

    def action(g: SourceGraph) -> tuple[list[str], bool]:
        if q.kind == "route":
            return route(run, g, q.target, q.focus)
        if q.kind == "phrase":
            return phrase(run, g, q.target)
        if q.kind == "criterion":
            return criterion(run, g, q.target), False
        return subject(run, g, q.target), False

    return _execute(run, action, q)


def proof(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    citation: str,
    *,
    page: int = 1,
    budget: Budget = DEFAULT_BUDGET,
) -> str:
    """Expand one cited proof page without forwarding-call compression."""
    run = Run(conn, cfg, budget, continuing=False)
    return _execute(run, lambda g: (proof_lines(run, g, citation, page), False))
