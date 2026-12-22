"""Read-only Source Map explanations and proofs. Never derive intent from an implementation."""

import sqlite3
from collections.abc import Callable
from typing import Literal

from dokimos.codemap import map_metadata
from dokimos.codemap.trace._explain import Run, lookup, proof_lines, subject
from dokimos.codemap.trace._format import DEFAULT_BUDGET, Budget, Stop, format_reply
from dokimos.core.config import WorkspaceConfig
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.codemap_store import Partial, SourceGraph

__all__ = ["DEFAULT_BUDGET", "Budget", "explain", "proof"]


def _elapsed(run: Run) -> int:
    return max(0, int((run.clock() - run.started) * 1000))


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
        f" Nodes visited: {visited}. Elapsed: {_elapsed(run)} ms.",
        limit.endswith(("ms deadline", "database time limit")),
    )


def _execute(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    *,
    budget: Budget,
    cursor: str | None,
    scope_parts: tuple[object, ...] | None,
    compress: bool,
    action: Callable[[Run, SourceGraph], tuple[list[str], bool]],
) -> str:
    run = Run(budget, continuing=bool(cursor), helpers=cfg.map.permission_helpers)
    g: SourceGraph | None = None
    stop = Stop()
    scope = ""
    saved = None

    def reply(lines: list[str], short: bool) -> str:
        body = format_reply(lines, run.gaps.values(), short, stop, scope, cursor, budget.options())
        usage = f"bytes={len(body.encode())} ms={_elapsed(run)}"
        return f"{body}\nmap saved freshness=unchecked {usage} {map_metadata(saved)}"

    try:
        view = store.open_workspace(
            conn,
            cfg,
            max_nodes=budget.max_nodes,
            max_links=budget.max_links,
            check=run.check,
            compress=compress,
        )
        saved = store.saved_ms(conn)
        run.entries = view.entries
        for text, tier, flag in view.gaps:
            run.add_gap(text, tier=tier, flag=flag)
        g = view.graph
        if scope_parts is not None:
            scope = g.generation[:12] + db.fingerprint(g.generation, *scope_parts, cfg.map.permission_helpers)
        run.check()
        lines, short = action(run, g)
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

    def action(run: Run, g: SourceGraph) -> tuple[list[str], bool]:
        if kind in {"route", "phrase"}:
            return lookup(run, g, target, focus, phrase=kind == "phrase")
        if kind == "criterion":
            for entry, label in run.entries:
                if entry.fact.general and entry.spec.id == target:
                    return [store.format_claim(entry, label)], False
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

    def action(run: Run, g: SourceGraph) -> tuple[list[str], bool]:
        lines, node = proof_lines(run, g, citation, page)
        digest = db.source_digest(conn, node.repo, node.path) or "unknown"
        lines[0] += f" · cited source digest {digest}"
        return lines, False

    return _execute(
        conn,
        cfg,
        budget=budget,
        cursor=None,
        scope_parts=None,
        compress=False,
        action=action,
    )
