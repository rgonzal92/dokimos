"""Read-only Source Map explanations and proofs. Never derive intent from an implementation."""

import sqlite3
from collections.abc import Callable
from typing import Literal

from dokimos.codemap import map_metadata
from dokimos.codemap.trace._format import DEFAULT_BUDGET, Budget, Stop, format_reply
from dokimos.codemap.trace._lookup import criterion, lookup, proof_lines, subject
from dokimos.codemap.trace._run import Run
from dokimos.core.config import WorkspaceConfig
from dokimos.store import db
from dokimos.store.codemap_store import Partial, SourceGraph

__all__ = ["DEFAULT_BUDGET", "Budget", "explain", "proof"]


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
    run: Run,
    action: Callable[[SourceGraph], tuple[list[str], bool]],
    *,
    compress: bool,
    cursor: str | None = None,
    scope_parts: tuple[object, ...] | None = None,
) -> str:
    g: SourceGraph | None = None
    stop = Stop()
    scope = ""

    def reply(lines: list[str], short: bool) -> str:
        body = format_reply(lines, run.gaps.values(), short, stop, scope, cursor, run.budget.options())
        usage = f"bytes={len(body.encode())} ms={run.elapsed_ms()}"
        return f"{body}\nmap saved freshness=unchecked {usage} {map_metadata(run.saved)}"

    try:
        g = run.open(compress=compress)
        if scope_parts is not None:
            helpers = run.cfg.map.permission_helpers
            scope = g.generation[:12] + db.fingerprint(g.generation, *scope_parts, helpers)
        run.check()
        lines, short = action(g)
        run.check()
        return reply(lines, short)
    except Partial as exc:
        limit = str(exc)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            limit = "database time limit"
        else:
            raise
    stop = _stopped(run, g, limit)
    return reply(run.kept if g else [], not g or len(run.kept) <= 1)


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
    run = Run(conn, cfg, budget, continuing=bool(cursor))

    def action(g: SourceGraph) -> tuple[list[str], bool]:
        if kind in {"route", "phrase"}:
            return lookup(run, g, target, focus, phrase=kind == "phrase")
        if kind == "criterion":
            return criterion(run, g, target), False
        return subject(run, g, target), False

    return _execute(
        run,
        action,
        compress=kind in {"route", "phrase"},
        cursor=cursor,
        scope_parts=(kind, target, focus),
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
    run = Run(conn, cfg, budget, continuing=False)

    def action(g: SourceGraph) -> tuple[list[str], bool]:
        lines, node = proof_lines(run, g, citation, page)
        digest = db.source_digest(conn, node.repo, node.path) or "unknown"
        lines[0] += f" · cited source digest {digest}"
        return lines, False

    return _execute(run, action, compress=False)
