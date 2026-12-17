"""Pure bounded reply formatting, typed gaps, and effect presentation for Source Map traces."""

import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Literal

import msgspec

from dokimos.core.models import Effect, Symbol
from dokimos.core.sanitize import PRIVATE, evidence_text, fence, shown_pattern
from dokimos.core.sanitize import shown as safe
from dokimos.store.db import fingerprint
from dokimos.store.evidence import Entry
from dokimos.store.findings import normalize_route

type StatusFlag = Literal["offline", "stale", "withheld", "ambiguous", "competing", "conflict"]
type GapTier = Literal[0, 1, 2]
type IssueTag = tuple[str, GapTier, StatusFlag | None]

STATUS_ORDER: tuple[StatusFlag, ...] = ("offline", "stale", "withheld", "ambiguous", "competing", "conflict")
_RULE_VALUES = {"", "true", "false", "String", "Int", "Boolean", "Float", "ID"}
_EFFECT_ACTIONS = frozenset(
    "event transition calls sets reads writes renders binds displays requests handles throws returns".split()
)


class Budget(msgspec.Struct, frozen=True):
    timeout: float | None = None
    max_nodes: int = 8000
    max_links: int = 32000
    max_settings: int = 256
    started: float | None = None
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        if (
            (self.timeout is not None and self.timeout < 0)
            or self.max_nodes < 1
            or self.max_links < 0
            or self.max_settings < 0
        ):
            raise ValueError("Budget limits must be non-negative")


DEFAULT_BUDGET = Budget()


class Gap(msgspec.Struct, frozen=True):
    text: str
    tier: GapTier = 2
    flag: StatusFlag | None = None


class Fact(msgspec.Struct, frozen=True):
    text: str
    tier: Literal[0, 1, 2, 3] = 2


def title(item: Symbol) -> str:
    if item.kind not in {"api", "route"}:
        return safe(item.name)
    return shown_pattern(normalize_route(item.name.partition(" ")[0]))


def format_rules(item: Symbol) -> list[str]:
    result = []
    for field, kind, value in item.rules:
        if kind in {"guard_branch", "authorize"}:
            result.append("guard present" if kind == "guard_branch" else "authorization required")
        elif kind in {"required", "optional"} and value in _RULE_VALUES:
            result.append(f"{safe(field)} {kind}")
        elif kind in {"min", "max"} and re.fullmatch(r"-?\d{1,4}", value):
            result.append(f"{safe(field)} {kind} {value}")
        elif (
            kind == "enum"
            and len(value) <= 120
            and re.fullmatch(r"[A-Za-z_]\w*(?:\|[A-Za-z_]\w*)*", value, re.ASCII)
            and not PRIVATE.search(value)
        ):
            result.append(f"{safe(field)} enum {value}")
        else:
            result.append(f"{safe(field)} constraint, check owner")
    return result


def describe_effect(effect: Effect) -> tuple[str, bool]:
    if effect.action not in _EFFECT_ACTIONS:
        raise ValueError("Invalid effect")
    detail = " ".join(filter(None, [effect.action, effect.subject, effect.value]))
    if effect.when:
        detail += " if " + effect.when
    if PRIVATE.search(detail) or not re.fullmatch(r"[\w .?!,()/&|<>=-]{1,520}", detail):
        return "condition or effect withheld", True
    return detail, False


def has_unknown(effect: Effect) -> bool:
    return any("?" in part.replace("??", "") for part in (effect.subject, effect.value, effect.when))


def format_claim(entry: Entry, label: str) -> str:
    f = entry.fact
    scope = "/".join(filter(None, [f.scope, f.role, f.build]))
    bound = f" {f.bound}" if f.bound is not None else ""
    cond = " if " + f.when.render() if f.when else ""
    return (
        f"{label} [{entry.spec.id} {scope}] {safe(f.subject)} {f.relation} {f.target}{bound}{cond}"
        f" because {f.reason} ({safe((entry.spec.source_repo or entry.spec.repo) + ':' + f.source)}:{f.line})"
    )


def format_reply(
    lines: list[str],
    gaps: Iterable[Gap],
    started: float,
    clock: Callable[[], float],
    short: bool,
    stop: str = "",
    scope: str = "",
    cursor: str | None = None,
    *,
    timed_out: bool = False,
) -> str:
    """Pure bounded reply renderer over typed gaps."""
    cap = 1200 if short else 3000
    body: list[str] = []
    gap_list = sorted(gaps, key=lambda g: g.text)
    grouped: dict[str, list[Gap]] = defaultdict(list)
    for gap in gap_list:
        grouped[gap.text.partition(" at ")[0]].append(gap)
    ranked_notices: list[tuple[int, str]] = []
    for group in grouped.values():
        tier = min(item.tier for item in group)
        label = "Gap: " + group[0].text + (f" (+{len(group) - 1} more)" if len(group) > 1 else "")
        ranked_notices.append((tier, label))
    ranked_notices.sort(key=lambda pair: pair[0])
    notices = [label for _, label in ranked_notices]
    limit = 2 if short else 6
    present = {gap.flag for gap in gap_list if gap.flag is not None}
    flags = [flag for flag in STATUS_ORDER if flag in present]
    entries = [stop] if stop else []
    if cursor is None and lines and lines[0].startswith("Saved "):
        entries.append(lines[0])
        lines = lines[1:]
    if flags:
        entries.append("Status " + ", ".join(flags))
    for index, notice in enumerate(notices):
        safe_notice = evidence_text(notice.replace("\n", " ").replace("\r", " "))
        if PRIVATE.search(safe_notice):
            safe_notice = "Gap: Sensitive detail withheld. Check source."
        if len(safe_notice.encode()) > 400:
            safe_notice = safe_notice.encode()[:390].decode(errors="ignore") + "..."
        notices[index] = safe_notice
    scope_id = fingerprint(scope)[:12] + "."
    prefix = scope_id + fingerprint(scope, notices, stop, flags)[:16] + "."
    offset = 0
    # A timed walk can discover new groups before the old offset on its next run.
    restart = scope_id + "restart"
    if timed_out and cursor and (not scope or cursor.startswith(scope_id)):
        return fence(stop + " Retry the same --gaps lookup. The full gap list could not be checked.")
    if scope and timed_out and cursor is None:
        entries.append(f"Restart the gap list with --gaps {restart}")
    elif scope and cursor == restart:
        entries.append(
            "Gap list restarted after a timeout." if notices else "Gap list restarted. No gaps found."
        )
    elif cursor is not None:
        suffix = cursor.removeprefix(prefix)
        if suffix == cursor or not re.fullmatch(r"[1-9][0-9]{0,7}", suffix) or int(suffix) >= len(notices):
            return fence("Saved gaps changed or continuation invalid. Restart the original query.")
        offset = int(suffix)
    available = cap - 300 - sum(len(x.encode()) + 1 for x in entries)
    end = offset
    for safe_notice in notices[offset : offset + limit]:
        cost = len(safe_notice.encode()) + 1
        if cost > available:
            break
        entries.append(safe_notice)
        available -= cost
        end += 1
    if end < len(notices):
        hint = (
            f"Repeat with --gaps {prefix}{end}"
            if scope and not timed_out and end > offset
            else "Narrow the scope."
        )
        entries.append(f"partial: {len(notices) - end} gap groups omitted. {hint}")
    if cursor is None:
        entries += lines
    size = 0
    for line in entries:
        line = evidence_text(line.replace("\n", " ").replace("\r", " "))
        if PRIVATE.search(line):
            line = "Sensitive detail withheld. Check source."
        if len(body) >= 53 or size + len(line.encode()) > cap - 180:
            body.append(f"partial: {len(entries) - len(body)} lines omitted. Narrow or expand a citation.")
            break
        body.append(line)
        size += len(line.encode()) + 1
    wrapped = fence("\n".join(body))
    elapsed = max(0, int((clock() - started) * 1000))
    return f"{wrapped}\nmap saved freshness=unchecked bytes={len(wrapped.encode())} ms={elapsed}"
