"""Read-only display of Source Map sync summaries, warnings, route history, and impact."""

import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from itertools import groupby

import msgspec

from dokimos.codemap import NON_CODE
from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import MapQuery
from dokimos.core.sanitize import evidence_text, fence, shown
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.navigation import stored_totals

_REPORT_BYTES = 30000
_MISMATCH = (
    "This --after value does not match the lookup. Repeat the printed command with every option. "
    "Restart the lookup without --after if the warnings changed."
)


def unresolved_report(conn: sqlite3.Connection, cfg: WorkspaceConfig, query: MapQuery) -> str:
    source = query.source or 1
    repos = [r.id for r in cfg.repos]
    generation, _ = store.check_workspace(conn, cfg)
    entries = store.warnings(conn, repos, source, include_targets=query.details)
    if not query.files:
        rows = _breakdown(entries, source)
        return fence("\n".join(rows), max_lines=len(rows), max_chars=_REPORT_BYTES)
    rows, assets = _file_rows(entries, query)
    heading = f"Source {source} · warnings by file"
    command = f"map unresolved --source {source} --files"
    if query.details:
        heading += " and target"
        command += " --details"
    if query.reason:
        heading += f"\n{query.reason} — {store.REASONS[query.reason]}"
        command += f' --reason "{query.reason}"'
    if assets:
        noun, them = ("import", "it") if assets == 1 else ("imports", "them")
        heading += f'\nLeft out {assets} asset {noun}. To list {them}, add --reason "asset import".'
    digest = db.fingerprint(generation, source, repos[source - 1], query.reason, query.details, rows)
    return _warning_page(rows, heading, command, digest, query.after)


def _warning_page(rows: list[str], heading: str, command: str, digest: str, after: str | None) -> str:
    def cursor(index: int) -> str:
        return f"{db.fingerprint(digest, index)}.{index}"

    offset = 0
    if after is not None:
        suffix = after.rpartition(".")[2]
        offset = int(suffix) if re.fullmatch("[1-9][0-9]{0,8}", suffix) else 0
        if not offset or offset >= len(rows) or cursor(offset) != after:
            raise SettingsError(_MISMATCH)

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


def _file_rows(entries: tuple[store.WarningEntry, ...], query: MapQuery) -> tuple[list[str], int]:
    """Return display-safe rows and the number of asset imports left out of them."""
    rows = []
    assets = 0
    for (ext, kind, label), group in groupby(entries, key=lambda e: (e.ext, e.kind, e.reason)):
        if query.reason is not None and query.reason != label:
            continue
        if query.reason is None and label == "asset import":
            assets += sum(item.count for item in group)
            continue
        hidden = withheld = 0
        for item in group:
            if ":" in item.path or shown(item.path) == "[withheld]" or evidence_text(item.path) != item.path:
                hidden += 1
                withheld += item.count
            elif query.details:
                for target in item.targets:
                    rows.append(f"{ext} {kind}=1 ({label}) {item.path} -> {target}")
            else:
                rows.append(f"{ext} {kind}={item.count} ({label}) {item.path}")
        if hidden:
            rows.append(f"{ext} {kind}={withheld} ({label}) [withheld] files={hidden}")
    return rows, assets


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
    with db.read(conn):
        summary = store.sync_summary(conn, cfg)
        gaps = store.source_gaps(conn, cfg)
        pages, used = stored_totals(conn)
    counts = msgspec.structs.asdict(stats)
    refreshed = counts.pop("history_refreshed")
    if not counts["knowledge_gaps"]:
        counts.pop("knowledge_gaps")
    lines = [" ".join(f"{k}={v}" for k, v in counts.items() if isinstance(v, int))]
    if not stats.publication or stats.publication.generation != summary.generation:
        raise SettingsError("The Source Map changed before the summary was ready. Retry map sync.")
    if pages != stats.pages or used:
        lines.append(
            f"Stored totals: pages={pages} ({stats.pages} declared in indexed source) "
            f"locators={stats.locators} ({used} used in a browser)"
        )
    lines.append(f"Generation {summary.generation}")
    if stats.knowledge_gaps:
        for key, reason in summary.gaps[:5]:
            lines.append(f"Declaration {shown(key)} rejected ({reason})")
        if len(summary.gaps) > 5:
            lines.append(f"{len(summary.gaps) - 5} additional declaration gaps.")
    lines.extend(_coverage(cfg, stats, summary, gaps))
    lines.extend(_breakdown(tuple(w for w in summary.warnings if w.reason not in store.NOTED_REASONS)))
    lines.append("Top routes by 30-day File Changes")
    lines.append(_history_line(summary.history, refreshed))
    lines.extend(f"{route} {count}" for route, count in summary.top_churn_routes)
    return fence("\n".join(lines), max_lines=max(1, len(lines)), max_chars=_REPORT_BYTES)


def _excluded(stats: store.SyncResult, key: str, index: int) -> list[str]:
    groups: dict[str, list[tuple[int, str]]] = {}
    for (repo, ext), count in stats.unsupported.items():
        if repo == key and ext not in {"generated", "build_folders", "build_folders_partial"}:
            groups.setdefault("Note" if ext in NON_CODE else "Gap", []).append((-count, ext))
    lines = []
    if skipped := stats.unsupported.get((key, "generated")):
        lines.append(f"Note: Source {index} generated or migration C# files skipped={skipped}.")
    for name, tail in (("build_folders", ""), ("build_folders_partial", " (partial count)")):
        if (found := stats.unsupported.get((key, name))) is not None:
            lines.append(f"Note: Source {index} skipped in build folders={found}{tail}.")
    for label, entries in sorted(groups.items()):
        detail = " ".join(f"{ext}={-n}" for n, ext in sorted(entries)[:5])
        tail = f" (+{len(entries) - 5} other types)" if len(entries) > 5 else ""
        lines.append(f"{label}: Source {index} not indexed {detail}{tail}.")
    return lines


def _excluded_targets(targets: Counter[str], index: int) -> list[str]:
    ranked = sorted(targets.items(), key=lambda item: (-item[1], item[0]))
    lines = [
        f"Note: Source {index} excluded target {label} ({n} import{'s' if n > 1 else ''}, not indexed)."
        for label, n in ranked[:5]
    ]
    if (more := len(ranked) - 5) > 0:
        lines.append(f"Note: Source {index} has {more} more excluded target{'s' if more > 1 else ''}.")
    return lines


def _test_gaps(kind: str, names: Counter[str], index: int) -> list[str]:
    ranked = sorted(names.items())
    lines = [f"Gap: Source {index} {kind}{' in ' * bool(name)}{name}={n}." for name, n in ranked[:12]]
    if rest := ranked[12:]:
        total = sum(n for _, n in rest)
        noun = "page classes" if kind == "unbound locators" else "navigation calls"
        lines.append(f"Gap: Source {index} {kind} in {len(rest)} other {noun} not listed={total}.")
    return lines


def _coverage(
    cfg: WorkspaceConfig, stats: store.SyncResult, summary: store.SyncSummary, gaps: dict[int, str]
) -> list[str]:
    lines = []
    for index, (files, nodes) in enumerate(summary.repo_counts, 1):
        if index in gaps:
            lines.append("Gap: " + gaps[index])
        else:
            key = cfg.repos[index - 1].id
            lines.append(f"Source {index} files={files} nodes={nodes} ({shown(key)})")
            lines.extend(_excluded(stats, key, index))
            for kind, names in sorted(stats.test_gaps.get(key, {}).items()):
                lines.extend(_test_gaps(kind, names, index))
            if assets := sum(
                w.count for w in summary.warnings if w.source == index and w.reason == "asset import"
            ):
                lines.append(f"Note: Source {index} assets not indexed={assets}.")
            lines.extend(_excluded_targets(summary.excluded.get(key, Counter()), index))
            for (repo, reason), count in sorted(summary.incomplete.items()):
                if repo == key:
                    noted = ("dynamic expressions not summarized", "guard with no effect found")
                    prefix = "Note" if reason in noted else "Gap"
                    lines.append(
                        f"{prefix}: Source {index} {reason} in {count} file{'s' if count > 1 else ''}."
                    )
    if len(cfg.repos) > 20:
        lines.append(f"{len(cfg.repos) - 20} additional source summaries omitted.")
        missing = [gap for index, gap in gaps.items() if index > 20]
        lines.extend("Gap: " + gap for gap in missing[:5])
        if len(missing) > 5:
            lines.append(f"Gap: {len(missing) - 5} more offline sources.")
    return lines


def chain_lines(impact: store.Impact, *, brief: bool = False) -> list[str]:
    """Render the chain from matched code outward. `brief` leaves out conditions listed elsewhere."""
    direct: list[tuple[int, str]] = []
    named: list[tuple[str, str]] = []
    rest: list[str] = []
    for step in impact.steps:
        rest.extend(step.callers if brief else (*step.callers, *step.reads))
        line = f"{step.label}{step.operation if brief else ''} ({step.site})"
        targets = ", ".join(
            dict.fromkeys(
                f"{t.label} if {t.condition}" if t.condition and not brief else t.label
                for t in step.targets
                if not (brief and t.gate)
            )
        )
        full = f"{line} -> {targets}" if targets else line
        leads = step.hops is not None or step.named
        if not leads or len(targets) > 300:
            rest.append(full)
        if leads:
            line = line if len(targets) > 300 else full
            if step.hops is not None:
                direct.append((step.hops, line))
            else:
                named.append((step.site, line))
    first, matches = ([line for _, line in sorted(group)] for group in (direct, named))
    return [*impact.gaps, *first, *impact.notes, *matches, *rest]


def _page_preview(impact: store.Impact) -> list[str]:
    """Reserve room for history, gaps, continuation, and fencing before counting complete Pages."""
    room = _REPORT_BYTES - 900
    lines: list[str] = []
    for page in impact.pages:
        line = f"{page.route_pattern} (30-day File Changes {page.churn_30d}) {page.reason}"
        room -= len(evidence_text(line).encode()) + 1
        if room < 0:
            break
        lines.append(line)
    if impact.pages and not lines:
        raise SettingsError("Gap: Impact path too long. Paths remaining unknown. Use Trace.")
    if omitted := len(impact.pages) - len(lines) + len(impact.more):
        after = impact.cursors[len(lines) - 1]
        lines.append(f"Gaps: affected Pages not shown ({omitted}). Repeat with --after {after}")
    return lines


def impact_report(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, target: str, top: int = 10, after: str | None = None
) -> str:
    with db.read(conn):
        ranked = store.compute_impact(conn, cfg, target, top, after=after)
        history = store.history_status(conn) if ranked.pages else None
    lines = _page_preview(ranked)
    if history is not None:
        lines.insert(0, _history_line(history))
    if ranked.restarted:
        lines.insert(0, "Generation changed. Restarted this Impact lookup from the first Page.")
    room = _REPORT_BYTES - len(fence("").encode()) - len(evidence_text("\n".join(lines)).encode()) - 128
    details = [*chain_lines(ranked), *(rule.text for rule in ranked.rules)]
    for index, detail in enumerate(details):
        room -= len(evidence_text(detail).encode()) + 1
        if room < 0:
            lines.append(f"Gap: Additional lines omitted. {len(details) - index} lines clipped. Try Trace.")
            break
        lines.append(detail)
    if not ranked.pages and not details:
        lines.append("No matches in saved evidence. Paths remaining unknown. Try Find or Trace.")
    return fence("\n".join(lines), max_lines=len(lines), max_chars=_REPORT_BYTES, whole_lines=True)
