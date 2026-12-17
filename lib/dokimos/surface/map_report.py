"""Read-only display of saved warning groups and route history."""

import posixpath
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime

import msgspec

from dokimos.core import SettingsError
from dokimos.core.sanitize import evidence_text, fence, shown
from dokimos.store import codemap_store as store
from dokimos.store import evidence


def target_label(path: str, ref: str) -> str:
    if not ref:
        return "target unavailable"
    module, _, name = ref.rpartition("#")
    if (
        not re.fullmatch(r"@?[\w./-]+(?:\?raw)?", module)
        or not re.fullmatch(r"\w+|\*", name)
        or module.startswith("/")
    ):
        return "[withheld]"
    if module.startswith("."):
        module = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
    label = module + "#" + name
    check = label.removeprefix("@").replace("?raw", "").replace("*", "all")
    return label if shown(check) == check and evidence_text(label) == label else "[withheld]"


def warning_page(
    conn: sqlite3.Connection,
    repos: list[str],
    generation: str,
    source: int,
    reason: str | None,
    after: str | None,
    details: bool = False,
) -> str:
    targets: dict[tuple[str, str, str], list[str]] = {}
    groups = store.warning_groups(conn, repos, source, targets if details else None)
    rows = []
    for (_, ext, kind, label), files in sorted(groups.items()):
        if reason is not None and reason != label:
            continue
        hidden = withheld = 0
        for path, count in sorted(files.items()):
            if ":" in path or shown(path) == "[withheld]" or evidence_text(path) != path:
                hidden += 1
                withheld += count
            elif details:
                for ref in sorted(targets[path, kind, label]):
                    rows.append(f"{ext} {kind}=1 ({label}) {path} -> {target_label(path, ref)}")
            else:
                rows.append(f"{ext} {kind}={count} ({label}) {path}")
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
    digest = evidence.fingerprint(generation, source, repos[source - 1], reason, details, rows)

    def cursor(index: int) -> str:
        return f"{evidence.fingerprint(digest, index)}.{index}"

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


def breakdown(conn: sqlite3.Connection, repos: Iterable[str], source: int | None = None) -> list[str]:
    groups = sorted(store.warning_groups(conn, repos, source).items())
    visible = groups[:20] if source is None and len(groups) > 21 else groups
    rows = [
        f"Source {n} {ext} {kind}={files.total()} ({reason})" for (n, ext, kind, reason), files in visible
    ]
    if len(visible) < len(groups):
        hidden = groups[20:]
        sources = sorted({key[0] for key, _ in hidden})
        numbers = ", ".join(map(str, sources[:5]))
        if len(sources) > 5:
            numbers += f" and {len(sources) - 5} more"

        def totals(items: list[tuple[store.WarningGroup, Counter[str]]]) -> str:
            counts: Counter[str] = Counter()
            for key, files in items:
                counts[key[2]] += files.total()
            return f"unresolved={counts['unresolved']} alias={counts['alias']}"

        rows.append(
            f"{len(hidden)} groups omitted. Visible {totals(visible)}. Omitted {totals(hidden)}. "
            f"Sources {numbers}. Use map unresolved --source {sources[0]}."
        )
    return rows or ([] if source is None else [f"Source {source} has no unresolved references."])


def history_line(conn: sqlite3.Connection, refreshed: int | None = None) -> str:
    times, saved = store.read_history(conn)
    if not times:
        return "Git history · no sources"
    latest = max((t for t in times.values() if t is not None and 0 <= t < 253_402_300_800_000), default=None)
    when = "time unknown"
    if latest is not None:
        when = "saved " + datetime.fromtimestamp(latest / 1000, UTC).isoformat(timespec="milliseconds")
    action = "" if refreshed is None else " · recalculated" if refreshed else " · reused"
    line = f"Git history{action} · {when} · "
    unknown = line + "history status not recorded"
    try:
        stamp, outcomes = msgspec.json.decode(saved, type=tuple[int, dict[str, str]])
    except (msgspec.DecodeError, RecursionError):
        return unknown
    # A previous build can replace the route counts without updating this metadata.
    if stamp != latest or outcomes.keys() != times.keys() or any(t != stamp for t in times.values()):
        return unknown
    statuses = set(outcomes.values())
    if statuses - {"available", "empty", "unavailable"}:
        return unknown
    if "unavailable" in statuses:
        status = "partial" if len(statuses) > 1 else "unavailable"
        return (
            f"{line}{status}. Missing history can undercount changes and affect ranking. "
            "Retry map sync --full when Git history is available."
        )
    return line + ("available" if "available" in statuses else "empty")
