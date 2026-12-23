"""Pure bounded reply formatting, typed gaps, and effect presentation for Source Map traces."""

import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from fnmatch import fnmatchcase
from functools import lru_cache
from typing import Literal

import msgspec

from dokimos.core.endpoints import declared_page_route, normalize_route
from dokimos.core.models import Effect, Symbol
from dokimos.core.sanitize import PRIVATE, describe_rule, evidence_text, fence, operation_kind, shown_pattern
from dokimos.core.sanitize import shown as safe
from dokimos.store.codemap_store import DEFAULT_ENV, WorkspaceEnv
from dokimos.store.db import fingerprint

type StatusFlag = Literal["offline", "stale", "withheld", "ambiguous", "competing", "conflict"]
type GapTier = Literal[0, 1, 2]

_MAP_METADATA_BYTES = 130
_PROOF_BYTES = 1800
STATUS_ORDER: tuple[StatusFlag, ...] = ("offline", "stale", "withheld", "ambiguous", "competing", "conflict")


class Budget(msgspec.Struct, frozen=True):
    timeout: float | None = None
    max_nodes: int = 8000
    max_links: int = 32000
    max_settings: int = 256
    started: float | None = None
    clock: Callable[[], float] = time.monotonic
    env: WorkspaceEnv = DEFAULT_ENV
    on_timeout: Callable[[], None] | None = None

    def __post_init__(self) -> None:
        if (
            (self.timeout is not None and self.timeout < 0)
            or self.max_nodes < 1
            or self.max_links < 0
            or self.max_settings < 0
        ):
            raise ValueError("Budget limits must be non-negative")

    def options(self) -> str:
        """The chosen limits, to repeat in a printed continuation."""
        chosen = f" --timeout {self.timeout}" if self.timeout is not None else ""
        if self.max_nodes != DEFAULT_BUDGET.max_nodes:
            chosen += f" --max-nodes {self.max_nodes}"
        return chosen


DEFAULT_BUDGET = Budget()


class Gap(msgspec.Struct, frozen=True):
    text: str
    tier: GapTier = 2
    flag: StatusFlag | None = None


class Stop(msgspec.Struct, frozen=True):
    """Why a lookup stopped. Progress varies between runs, so it stays out of the gap-list cursor."""

    reason: str = ""
    progress: str = ""
    timed_out: bool = False


class Fact(msgspec.Struct, frozen=True):
    text: str
    tier: Literal[0, 1, 2, 3] = 2


def effect_tier(effect: Effect, withheld: bool) -> Literal[1, 2]:
    return 1 if effect.when and not withheld or effect.action == "event" else 2


def title(item: Symbol) -> str:
    if item.kind not in {"api", "route"}:
        return safe(item.name) + operation_kind(item)
    if item.kind == "route":
        return shown_pattern(declared_page_route(item.name))
    return shown_pattern(normalize_route(item.name.partition(" ")[0]))


def format_rules(item: Symbol) -> list[str]:
    return [describe_rule(field, kind, value) for field, kind, value in item.rules]


@lru_cache(maxsize=512)
def _permission_calls(guard: str, helpers: tuple[str, ...]) -> int:
    if not guard.startswith("(") or ("(" not in guard[1:] and "`" not in guard):
        return 0
    from ast_grep_py import SgRoot

    tree = SgRoot("if " + guard + " {}", "tsx").root()
    return sum(
        1
        for call in tree.find_all(kind="call_expression")
        if (fn := call.field("function"))
        and fn.kind() == "identifier"
        and any(fnmatchcase(fn.text(), p) for p in helpers)
    )


def guard_facts(
    item: Symbol, guards: dict[str, int], at_file: str, site: str, name: str, helpers: tuple[str, ...]
) -> list[Fact]:
    facts = []
    for kind, ref in item.refs:
        if kind == "guard":
            rule = describe_rule("", "guard", ref)
            count = _permission_calls(ref, helpers) if helpers and len(ref) <= 240 else 0
            if count:
                rule += f" [permission unverified, calls={count}]"
            lead = bool(count) or item.kind == "route" or not ref.startswith("(")
            line = f"{name} {rule} ({at_file}:{guards.get(ref, item.line)})"
            facts.append(Fact(line, tier=0 if lead else 2))
        elif kind in {"storage_key", "query_param", "flag"}:
            facts.append(Fact(f"{kind} {safe(ref)} ({site})", tier=2))
    return facts


def choice(path: str, reader: bool) -> str:
    return safe(declared_page_route(path)) + ("  input" if reader else "  name match")


def choices(controls: list[str], reasons: list[tuple[int, str]], grouped: dict[str, set[str]]) -> list[str]:
    if not (controls or reasons or grouped):
        return ["No match in indexed vocabulary. Check a name or route."]
    lines = ["Choose a Page or definition."]
    for name, pages in sorted(grouped.items()):
        lines.append(f"Pages linked to {name}. Trace a route for the source path.")
        lines.extend(sorted(pages))
    leads = controls + [s for _, s in sorted(reasons)]
    return lines + list(dict.fromkeys(leads))[:5]


def proof_page(lines: list[str], page: int, options: str) -> list[str]:
    """Fit at most ten complete proof lines, independently of changes to the gap list."""
    pages: list[list[str]] = [[]]
    room = _PROOF_BYTES
    for line in lines:
        cost = len(evidence_text(line).encode()) + 1
        if cost > _PROOF_BYTES:
            line = f"Gap: proof excerpt clipped ({cost - 1} bytes). Check the cited source."
            cost = len(line) + 1
        if cost > room or len(pages[-1]) == 10:
            pages.append([])
            room = _PROOF_BYTES
        pages[-1].append(line)
        room -= cost
    if page > len(pages):
        raise ValueError("Invalid page")
    left = sum(map(len, pages[page:]))
    next_page = f" · {left} lines remaining. Repeat with --page {page + 1}{options}" if left else ""
    return [f"Proof {page}/{len(pages)}{next_page}", *pages[page - 1]]


def _clean_line(text: str, fallback: str) -> str:
    cleaned = evidence_text(text.replace("\n", " ").replace("\r", " "))
    return fallback if PRIVATE.search(cleaned) else cleaned


def _gap_notices(gaps: Iterable[Gap]) -> tuple[list[str], list[StatusFlag]]:
    grouped: dict[str, list[Gap]] = defaultdict(list)
    present = set()
    for gap in sorted(gaps, key=lambda g: g.text):
        grouped[gap.text.partition(" at ")[0]].append(gap)
        present.add(gap.flag)
    notices = []
    for group in sorted(grouped.values(), key=lambda items: min(item.tier for item in items)):
        label = "Gap: " + group[0].text + (f" (+{len(group) - 1} more)" if len(group) > 1 else "")
        notice = _clean_line(label, "Gap: Sensitive detail withheld. Check source.")
        if len(notice.encode()) > 400:
            notice = notice.encode()[:390].decode(errors="ignore") + "..."
        notices.append(notice)
    return notices, [flag for flag in STATUS_ORDER if flag in present]


def _append_notices(entries: list[str], notices: list[str], offset: int, room: int, *, short: bool) -> int:
    room -= sum(len(x.encode()) + 1 for x in entries)
    limit = 2 if short else 6
    for notice in notices[offset : offset + limit]:
        room -= len(notice.encode()) + 1
        if room < 0:
            break
        entries.append(notice)
        offset += 1
    return offset


def _bounded_reply(entries: list[str], cap: int) -> str:
    body: list[str] = []
    size = 0
    for line in entries:
        line = _clean_line(line, "Sensitive detail withheld. Check source.")
        if len(body) >= 53 or size + len(line.encode()) > cap - 180:
            body.append(f"partial: {len(entries) - len(body)} lines omitted. Narrow or expand a citation.")
            break
        body.append(line)
        size += len(line.encode()) + 1
    return fence("\n".join(body))


def format_reply(
    result: tuple[list[str], bool],
    gaps: Iterable[Gap],
    stop: Stop,
    scope: str,
    cursor: str | None,
    options: str,
) -> str:
    """Pure bounded reply renderer over typed gaps."""
    lines, short = result
    cap = (1200 if short else 3000) - _MAP_METADATA_BYTES
    notices, flags = _gap_notices(gaps)
    entries = [stop.reason + stop.progress] if stop.reason else []
    if cursor is None and lines and lines[0].startswith("Saved "):
        entries.append(lines[0])
        lines = lines[1:]
    if flags:
        entries.append("Status " + ", ".join(flags))
    scope_id = fingerprint(scope)[:12] + "."
    prefix = scope_id + fingerprint(scope, notices, stop.reason, flags)[:16] + "."
    offset = 0
    # A timed walk can discover new groups before the old offset on its next run.
    restart = scope_id + "restart"
    if stop.timed_out and cursor and (not scope or cursor.startswith(scope_id)):
        return fence(entries[0] + " Retry the same --gaps lookup. The full gap list could not be checked.")
    if scope and stop.timed_out and cursor is None:
        entries.append(f"Restart the gap list with --gaps {restart}{options}")
    elif scope and cursor == restart:
        entries.append(
            "Gap list restarted after a timeout." if notices else "Gap list restarted. No gaps found."
        )
    elif cursor is not None:
        suffix = cursor.removeprefix(prefix)
        if suffix == cursor or not re.fullmatch(r"[1-9][0-9]{0,7}", suffix) or int(suffix) >= len(notices):
            return fence("Saved gaps changed or continuation invalid. Restart the original query.")
        offset = int(suffix)
    reserve = 300 if scope or stop.reason else 420 + _PROOF_BYTES
    end = _append_notices(entries, notices, offset, cap - len(options) - reserve, short=short)
    if end < len(notices):
        hint = (
            f"Repeat with --gaps {prefix}{end}{options}"
            if scope and not stop.timed_out and end > offset
            else "Narrow the scope."
        )
        entries.append(f"partial: {len(notices) - end} gap groups omitted. {hint}")
    if cursor is None:
        entries += lines
    return _bounded_reply(entries, cap)
