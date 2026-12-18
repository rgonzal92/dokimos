"""Read-only display of Source Map sync summaries, warnings, route history, and impact."""

import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from itertools import groupby

import msgspec

from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig
from dokimos.core.sanitize import evidence_text, fence, shown
from dokimos.store import codemap_store as store
from dokimos.store import db


def unresolved_report(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    source: int,
    files: bool = False,
    reason: str | None = None,
    after: str | None = None,
    details: bool = False,
) -> str:
    repos = [r.id for r in cfg.repos]
    generation, _ = store.check_workspace(conn, cfg)
    if not files:
        rows = _breakdown(store.warnings(conn, repos, source), source)
        return fence("\n".join(rows), max_lines=len(rows), max_chars=30000)
    entries = store.warnings(conn, repos, source, include_targets=details)
    rows = []
    for (ext, kind, label), group in groupby(entries, key=lambda e: (e.ext, e.kind, e.reason)):
        if reason is not None and reason != label:
            continue
        hidden = withheld = 0
        for item in group:
            if ":" in item.path or shown(item.path) == "[withheld]" or evidence_text(item.path) != item.path:
                hidden += 1
                withheld += item.count
            elif details:
                for target in item.targets:
                    rows.append(f"{ext} {kind}=1 ({label}) {item.path} -> {target}")
            else:
                rows.append(f"{ext} {kind}={item.count} ({label}) {item.path}")
        if hidden:
            rows.append(f"{ext} {kind}={withheld} ({label}) [withheld] files={hidden}")

    heading = f"Source {source} · warnings by file"
    command = f"map unresolved --source {source} --files"
    if details:
        heading += " and target"
        command += " --details"
    if reason:
        heading += f"\n{reason} — {store.REASONS[reason]}"
        command += f' --reason "{reason}"'
    digest = db.fingerprint(generation, source, repos[source - 1], reason, details, rows)

    def cursor(index: int) -> str:
        return f"{db.fingerprint(digest, index)}.{index}"

    offset = 0
    if after is not None:
        suffix = after.rpartition(".")[2]
        if (
            not re.fullmatch("[1-9][0-9]{0,8}", suffix)
            or int(suffix) >= len(rows)
            or cursor(int(suffix)) != after
        ):
            raise SettingsError(
                "Invalid continuation or changed warnings. Restart the lookup without --after."
            )
        offset = int(suffix)

    if not rows:
        return fence(heading + "\nNo matching warnings.")

    # Reserve room for the longest footer before adding whole, already display-safe rows.
    def footer(index: int) -> str:
        left = len(rows) - index
        return (
            f"{left} {'row' if left == 1 else 'rows'} remaining across unresolved and alias file groups. "
            f"Repeat with {command} --after {cursor(index)}"
        )

    remaining = 6000 - len(fence(heading)) - len(footer(0)) - len(str(len(rows))) - 1
    end = offset
    for row in rows[offset : offset + 50]:
        remaining -= len(row) + 1
        if remaining < 0:
            break
        end += 1
    page = [heading, *rows[offset:end]]
    if end < len(rows):
        page.append(footer(end))
    return fence("\n".join(page), max_lines=55)


def _breakdown(entries: tuple[store.WarningEntry, ...], source: int | None = None) -> list[str]:
    groups = [
        (key, sum(item.count for item in group))
        for key, group in groupby(entries, key=lambda e: (e.source, e.ext, e.kind, e.reason))
    ]
    visible = groups[:20] if source is None and len(groups) > 20 else groups
    rows = [f"Source {n} {ext} {kind}={total} ({reason})" for (n, ext, kind, reason), total in visible]
    if len(visible) < len(groups):
        hidden = groups[20:]
        sources = sorted({key[0] for key, _ in hidden})
        numbers = ", ".join(map(str, sources[:5]))
        if len(sources) > 5:
            numbers += f" and {len(sources) - 5} more"

        def totals(items: list[tuple[tuple[int, str, str, str], int]]) -> str:
            counts: Counter[str] = Counter()
            for key, total in items:
                counts[key[2]] += total
            return f"unresolved={counts['unresolved']} alias={counts['alias']}"

        rows.append(
            f"{len(hidden)} groups omitted. Visible {totals(visible)}. Omitted {totals(hidden)}. "
            f"Sources {numbers}. Use map unresolved --source {sources[0]}."
        )
    return rows or ([] if source is None else [f"Source {source} has no unresolved references."])


def _history_line(status: store.HistoryStatus, refreshed: int | bool | None = None) -> str:
    if not status.has_sources:
        return "Git history · no sources"
    when = (
        "saved " + datetime.fromtimestamp(status.saved_ms / 1000, UTC).isoformat(timespec="milliseconds")
        if status.saved_ms is not None
        else "time unknown"
    )
    action = "" if refreshed is None else " · recalculated" if refreshed else " · reused"
    line = f"Git history{action} · {when} · "
    if status.state == "unrecorded":
        return line + "history status not recorded"
    if status.state in {"partial", "unavailable"}:
        return (
            f"{line}{status.state}. Missing history can undercount changes and affect ranking. "
            "Retry map sync --full when Git history is available."
        )
    return line + status.state


def sync_report(conn: sqlite3.Connection, cfg: WorkspaceConfig, stats: store.SyncResult) -> str:
    summary = store.sync_summary(conn, cfg)
    counts = msgspec.structs.asdict(stats)
    refreshed = counts.pop("history_refreshed")
    if not counts["knowledge_gaps"]:
        counts.pop("knowledge_gaps")
    lines = [" ".join(f"{k}={v}" for k, v in counts.items() if isinstance(v, int))]
    if stats.knowledge_gaps:
        for key, reason in summary.gaps[:5]:
            lines.append(f"Declaration {shown(key)} rejected ({reason})")
        if len(summary.gaps) > 5:
            lines.append(f"{len(summary.gaps) - 5} additional declaration gaps.")
    for index, (files, nodes) in enumerate(summary.repo_counts, 1):
        lines.append(f"Source {index} files={files} nodes={nodes}")
    if len(cfg.repos) > 20:
        lines.append(f"{len(cfg.repos) - 20} additional source summaries omitted.")
    lines.extend(_breakdown(summary.warnings))
    lines.append("Top routes by 30-day File Changes")
    lines.append(_history_line(summary.history, refreshed))
    lines.extend(f"{route} {count}" for route, count in summary.top_churn_routes)
    return fence("\n".join(lines), max_lines=max(1, len(lines)), max_chars=30000)


def impact_report(conn: sqlite3.Connection, cfg: WorkspaceConfig, target: str, top: int = 10) -> str:
    with db.read(conn):
        ranked = store.compute_impact(conn, cfg, target, top, declared=None)
        history = store.history_status(conn) if ranked.pages else None
    lines = [f"{p.route_pattern} (30-day File Changes {p.churn_30d}) {p.reason}" for p in ranked.pages]
    if history is not None:
        lines.insert(0, _history_line(history))
    if ranked.more:
        lines.append(f"Gaps: affected Pages not shown ({len(ranked.more)})")
    lines.extend((*ranked.chain, *ranked.rules))
    body = "\n".join(lines) or "No matches. Run /dokimos:map or use the launcher with 'map sync'."
    return fence(body, max_lines=max(1, len(lines)), max_chars=30000, whole_lines=True)
