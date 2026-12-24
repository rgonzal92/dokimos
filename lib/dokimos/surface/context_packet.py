"""Assemble a bounded local briefing for one application."""

import re
import sqlite3
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Literal, NamedTuple, TypedDict, Unpack

import msgspec

from dokimos.codemap import map_metadata
from dokimos.codemap.sync import GitListingError, GitRunner, MapChanged, git, sync_repos, untracked_sources
from dokimos.core import SettingsError
from dokimos.core.config import Repo, WorkspaceConfig
from dokimos.core.obligations import ObligationInventory, TicketTerms
from dokimos.core.sanitize import cap_lines, evidence_text, fence, mask, shown
from dokimos.jira.client import Ticket, read_ticket, ticket_key
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.navigation import TEST_PREVIEW
from dokimos.surface import CAPABILITIES, browser_settings
from dokimos.surface._packet_pages import (
    FILE_SUFFIXES,
    FINDINGS_BUDGET,
    PAGE_BUDGET,
    STOPWORDS,
    fit_pages,
    page_details,
)
from dokimos.surface.map_report import chain_lines

RULE_LINES = 150
SECTIONS = (
    ("Ticket & Acceptance Criteria", 5000),
    ("Touched Files", 400),
    ("Impacted Pages & Iframes (with sample URLs)", PAGE_BUDGET + TEST_PREVIEW),
    ("Component-to-Backend Chain (repo:path:line)", 1800),
    ("Candidate Rules by Page (Constraints, Conditions & Edge-Case Seeds)", 7400),
    ("Rules and Prerequisites", 9200),
    ("Cached Locators (effects unknown)", 320),
    ("Known Open Findings", FINDINGS_BUDGET),
)


def _fit_rules[T](
    lines: list[T], size: int, render: Callable[[list[T]], list[str]] | None = None
) -> list[str]:
    """Keep whole leading rules within `size` and say how many were left out."""
    shown = render or (lambda kept: [str(x) for x in kept])
    lines = [x for x in lines if x]

    def fits(keep: int) -> list[str] | None:
        notice = [f"Notice: {len(lines) - keep} more rules: run trace"] if keep < len(lines) else []
        out = [*shown(lines[:keep]), *notice]
        # fence also stops at RULE_LINES lines.
        if len(out) < RULE_LINES and len("\n".join(map(evidence_text, out)).encode()) <= size:
            return out
        return None

    if len(lines) < RULE_LINES and (all_lines := fits(len(lines))) is not None:
        return all_lines
    low, high = 0, min(len(lines) - 1, RULE_LINES - 2)
    best = []
    while low <= high:
        keep = (low + high) // 2
        if (out := fits(keep)) is not None:
            best, low = out, keep + 1
        else:
            high = keep - 1
    return best


def _candidate_rules(warning: str, impact: store.Impact, size: int, query: str) -> list[str]:
    """Candidate Rules under each shown Page. Higher-ranked Pages keep more of theirs."""
    terms = store.words(query) - {"or"}
    groups: dict[str, list[str]] = {page.route_pattern: [] for page in impact.pages}
    turns = []
    for rule in impact.rules:
        if rule.gate:
            continue
        group = groups.setdefault(rule.page, [])
        priority = rule.kind in {"disabled", "hidden", "readOnly", "field"}
        named = len(terms & store.words(rule.subject))
        context = len(terms & (store.words(rule.path.rsplit(".", 1)[0]) | store.words(rule.page)))
        turns.append(
            (not (priority and (named or context)), -named if priority else 0, rule.page, len(group))
        )
        group.append(rule.text)
    routes = {route: j for j, route in enumerate(groups)}
    turns.sort(key=lambda rank: (rank[0], rank[1], routes[rank[2]] + rank[3], routes[rank[2]]))
    selected = [(route, groups[route][i]) for _, _, route, i in turns]

    def render(kept: list[tuple[str, str]]) -> list[str]:
        out = [warning] if warning else []
        by_route: dict[str, list[str]] = {}
        for route, text in kept:
            by_route.setdefault(route, []).append("  " + text)
        for route in groups:
            if lines := by_route.get(route):
                out += [route or "Other matched code", *lines]
        return out

    return _fit_rules(selected, size, render)


def _git_paths(repo: Repo, key: str, base: str | None, git_fn: GitRunner) -> tuple[set[str], str]:
    """Return verified paths and the reason for any incomplete coverage."""
    root = Path(repo.root).expanduser()
    if base is None:
        grep = f"--grep=(^|[^[:alnum:]]){key}([^[:alnum:]]|$)"
        log = git_fn(root, "log", "--extended-regexp", grep, "--format=", "--name-only", "-z", "--relative")
        if log is None:
            return set(), "ticket history unavailable"
        return {f"{repo.id}:{p}" for p in log.split("\0") if p}, ""
    commit = git_fn(root, "rev-parse", "--verify", "--quiet", "--end-of-options", base + "^{commit}")
    if not commit or not commit.strip().isalnum():
        return set(), "base unavailable"
    fork = git_fn(root, "merge-base", commit.strip(), "HEAD")
    if not fork or not fork.strip().isalnum():
        return set(), "merge base unavailable"
    diff = git_fn(root, "diff", "--name-only", "-z", "--relative", fork.strip())
    raw = git_fn(root, "ls-files", "-z", "--others", "--exclude-standard", "--", ".")
    changed = {f"{repo.id}:{p}" for p in (diff or "").split("\0") if p}
    problems = []
    if diff is None:
        problems.append("could not compare tracked files")
    if raw is None:
        problems.append("could not list untracked sources")
    else:
        changed.update(f"{repo.id}:{path}" for path in untracked_sources(root, repo.role, raw))
    return changed, ", ".join(problems)


def _git_gaps(gaps: list[tuple[str, str]], size: int = SECTIONS[1][1]) -> list[str]:
    """Group long lists by reason, preserving each reason even when IDs no longer fit."""
    header = [f"Git Gaps: {len(gaps)} repositories"] if len(gaps) > 1 else []
    lines = header.copy()
    for repo, reason in gaps:
        lines.append(f"Gap: {repo} {reason}")
        if len("\n".join(lines).encode()) > size:
            break
    else:
        return lines
    groups = {reason: f"Gap: {reason}" for _, reason in gaps}
    room = size - len("\n".join([*header, *groups.values()]).encode())
    if sum(len(repo.encode()) + 1 for repo, _ in gaps) > room:
        room -= len(f"\n{len(gaps)} IDs omitted")
    omitted = 0
    for repo, reason in gaps:
        cost = len(repo.encode()) + 1
        if cost > room:
            omitted += 1
        else:
            groups[reason] += " " + repo
            room -= cost
    notice = [f"{omitted} IDs omitted"] if omitted else []
    return [*header, *groups.values(), *notice]


def _keywords(ticket: Ticket) -> TicketTerms:
    """Keep literal names and phrases separate from the ranked file search and from ordinary words."""
    text = mask("\n".join((ticket.summary, ticket.criteria, ticket.description)))
    routes = re.compile(r"(?<![\w:/.])/(?!/)[\w:/-]+(?:\.[\w/-]+)*")
    named = [
        path
        for path in routes.findall(text)
        if path.split("/", 2)[1].lower() != "api" and Path(path).suffix.lower() not in FILE_SUFFIXES
    ]
    named += re.findall(r"""["“‘'`]([\w -]{1,80})["”’'`]""", text)
    named += re.findall(r"\b(?:and|or)\s+([A-Z]\w*)", text)
    text = routes.sub(" ", text)
    named += re.findall(r"\b[A-Z]\w+(?: [a-z]\w+){1,4}", text)
    words = [w for w in re.findall(r"[a-zA-Z]\w{2,}", text) if w.lower() not in STOPWORDS]
    terms = dict.fromkeys(w.lower() for w in words[:400])
    query = " OR ".join(f'"{w}"' for w in terms)
    return TicketTerms(query, tuple(dict.fromkeys(named))[:100], tuple(terms))


class _MapState(NamedTuple):
    """Which Source Map a packet used. The footer shows the kind, or the counts of a synced map."""

    kind: Literal["synced", "saved", "fallback", "stale", "missing"]
    warning: str = ""
    counts: str = ""
    synced: store.SyncResult | None = None

    def footer(self, saved_ms: int | None, cfg: WorkspaceConfig) -> str:
        revision = f" app_revision={cfg.app.revision}" if cfg.app.revision else ""
        return (
            f"map {self.counts or self.kind} {map_metadata(saved_ms)} {CAPABILITIES} {browser_settings(cfg)}"
            f"{cfg.map.changed_limits()}{revision}"
        )


_MISSING = _MapState("missing", "[WARN] No saved map. Run /dokimos:map.")


def _sync(
    conn: sqlite3.Connection, config: WorkspaceConfig, sync: Callable[..., store.SyncResult], **kwargs: object
) -> _MapState:
    """Refresh the map, or return the failure warning as an unchecked fallback."""
    try:
        try:
            stats = sync(conn, config.repos, **kwargs)
        except MapChanged:
            stats = sync(conn, config.repos, **kwargs)
    except MapChanged:
        return _MapState("fallback", "[WARN] Sources changed during refresh.")
    except GitListingError as exc:
        return _MapState("fallback", f"[WARN] {exc}")
    except OSError:
        return _MapState("fallback", "[WARN] Source folder unavailable.")
    except sqlite3.OperationalError as exc:
        if not db.busy(exc):
            raise
        return _MapState("fallback", "[WARN] Database busy.")
    counts = f"unresolved={stats.unresolved} alias={stats.alias} warnings={stats.warnings}"
    if stats.withheld_tests:
        counts += f" withheld_tests={stats.withheld_tests}"
    warning = counts if stats.warnings or stats.withheld_tests else ""
    return _MapState("synced", warning, f"parsed={stats.parsed} reused={stats.reused}", stats)


def _read_map[T](state: _MapState, read: Callable[[], T]) -> tuple[_MapState, T | None]:
    """Read the saved map, or say in the state why it cannot be used."""
    try:
        result = read()
    except (store.MapRefreshRequired, store.IncompatibleMap) as exc:
        if state.kind == "synced":
            raise
        refresh = state.kind == "saved" and isinstance(exc, store.MapRefreshRequired)
        warning = "Saved map needs refresh" if refresh else "No compatible saved map"
        prefix = state.warning or "[WARN]"
        return _MapState("stale", f"{prefix} {warning}. Run /dokimos:map."), None
    if state.kind == "fallback":
        state = state._replace(warning=state.warning + " Using the last saved map. Historical results only.")
    return state, result


class PacketRequest(msgspec.Struct, frozen=True):
    """Brief `target`, with any pasted ticket text, or the changes since `base`."""

    target: str | None = None
    paste: str | None = None
    base: str | None = None


class _Inputs(msgspec.Struct, frozen=True):
    """The request after reading its ticket and Git history."""

    ticket: Ticket
    target: str
    state: _MapState
    key: str = ""
    # Match the ticket's own words to code.
    wording: bool = False
    touched: list[str] | None = None
    gaps: list[tuple[str, str]] = []

    def lookup(self) -> tuple[list[str], TicketTerms]:
        """What to look up: the touched files or the target, and the ticket's own words."""
        terms = _keywords(self.ticket) if self.wording and not self.ticket.failed else TicketTerms()
        return self.touched if self.touched is not None else [self.target], terms


def _gather(
    request: PacketRequest,
    config: WorkspaceConfig,
    refresh: Callable[[], _MapState],
    fetch_ticket: Callable[..., Ticket],
    git_fn: GitRunner,
) -> _Inputs:
    base = request.base
    target = request.target if base is None else f"changes since {base}"
    if target is None:
        raise ValueError("Expected a target or a base")
    key = "" if base is not None else ticket_key(target, config.jira)
    # Pasted text without a key is matched like a ticket.
    need_ticket = bool(key or request.paste is not None)
    if base is not None and not config.repos:
        raise SettingsError("Configure a source repository before using --diff.")
    repos = config.repos if key or base is not None else ()
    pool = ThreadPoolExecutor(max_workers=8)
    try:
        ticket_fut = pool.submit(fetch_ticket, key, config.jira, request.paste) if need_ticket else None
        git_futs = [pool.submit(_git_paths, repo, key, base, git_fn) for repo in repos]
        # SQLite connection stays strictly on the main thread while I/O overlaps in workers.
        state = refresh()
        ticket = ticket_fut.result() if ticket_fut else Ticket(target, "", "", "")
        history = [fut.result() for fut in git_futs]
    finally:
        pool.shutdown(cancel_futures=True)
    gaps = [(shown(repo.id), gap) for repo, (_, gap) in zip(repos, history, strict=True) if gap]
    if base is not None and len(gaps) == len(repos):
        raise SettingsError(
            "No complete --diff comparison. Fetch the base or check repository access and retry. "
            + " ".join(_git_gaps(gaps))
        )
    touched = sorted({path for paths, _ in history for path in paths})
    known = touched if need_ticket or base is not None else None
    return _Inputs(ticket, target, state, key, base is None and need_ticket, known, gaps)


class _Ports(TypedDict, total=False):
    sync: Callable[..., store.SyncResult]
    fetch_ticket: Callable[..., Ticket]
    run_git: GitRunner


@contextmanager
def _open_packet(
    source: sqlite3.Connection | Path,
    config: WorkspaceConfig,
    request: PacketRequest,
    *,
    seconds: float = 1.0,
    **ports: Unpack[_Ports],
) -> Iterator[tuple[sqlite3.Connection | None, _Inputs]]:
    """Gather the ticket and history, then hold one snapshot of the map. A file is only read, never synced."""
    run_git = ports.get("run_git")

    def refresh() -> _MapState:
        if isinstance(source, Path):
            return _MapState("saved")
        runner = {} if run_git is None else {"run_git": run_git}
        return _sync(source, config, ports.get("sync", sync_repos), knowledge=config.knowledge, **runner)

    inputs = _gather(request, config, refresh, ports.get("fetch_ticket", read_ticket), run_git or git)
    if not isinstance(source, Path):
        with db.read(source):
            yield source if config.repos or inputs.state.kind != "synced" else None, inputs
    elif not source.is_file():
        yield None, msgspec.structs.replace(inputs, state=_MISSING)
    else:
        with db.snapshot(source, seconds=seconds) as snap:
            yield snap, inputs


def packet(
    source: sqlite3.Connection | Path,
    config: WorkspaceConfig,
    request: PacketRequest,
    **ports: Unpack[_Ports],
) -> str:
    """Answer `request` as Markdown. A connection is synced first, a file only read."""
    with _open_packet(source, config, request, **ports) as (conn, inputs):
        return _render(conn, config, inputs)


def obligations(
    source: sqlite3.Connection | Path,
    config: WorkspaceConfig,
    request: PacketRequest,
    **ports: Unpack[_Ports],
) -> ObligationInventory:
    """Everything the map holds about `request`, found the same way as its Context Packet."""
    with _open_packet(source, config, request, **ports) as (conn, inputs):
        return _inventory(conn, config, inputs)


class Briefing(msgspec.Struct, frozen=True):
    text: str
    obligations: ObligationInventory
    ticket_failed: bool


def briefing(
    source: sqlite3.Connection | Path,
    config: WorkspaceConfig,
    request: PacketRequest,
    **ports: Unpack[_Ports],
) -> Briefing:
    """The Context Packet and the Obligations behind it, from one ticket read and one view of the map."""
    with _open_packet(source, config, request, seconds=2.0, **ports) as (conn, inputs):
        text, found = _render(conn, config, inputs), _inventory(conn, config, inputs)
        return Briefing(text, found, inputs.ticket.failed)


def _inventory(
    conn: sqlite3.Connection | None, config: WorkspaceConfig, inputs: _Inputs
) -> ObligationInventory:
    targets, terms = inputs.lookup()
    state, found = inputs.state, None
    if conn is not None:
        read = partial(store.read_inventory, conn, config, targets, keywords=terms)
        state, found = _read_map(state, partial(read, synced=state.synced))
    ticket = inputs.ticket.summary if inputs.ticket.failed else ""
    history = (f"Gap: {repo} {reason}" for repo, reason in inputs.gaps)
    found = found or ObligationInventory()
    gaps = tuple(filter(None, (state.warning, ticket, *history, *found.gaps)))
    return msgspec.structs.replace(found, gaps=gaps)


def saved_context(conn: sqlite3.Connection, config: WorkspaceConfig, target: str) -> str:
    """Render a route, symbol or file using only the caller's read-only snapshot."""
    return _render(conn, config, _Inputs(Ticket(target, "", "", ""), target, _MapState("saved")))


def _touched_files(inputs: _Inputs, saved: store.PacketPages) -> list[str]:
    touched = [shown(p) for p in inputs.touched or ()]
    files: list[str] = []
    if saved.keyword:
        files.extend(saved.notes)
        label = ["Git paths without Page matches"] if touched else []
        touched = [*map(shown, saved.targets), *label, *touched]
    room = SECTIONS[1][1] - len("\n".join([*files, "Additional lines omitted.\n…"]).encode())
    return [*files, *_git_gaps(inputs.gaps, room), *touched]


def _render(conn: sqlite3.Connection | None, config: WorkspaceConfig, inputs: _Inputs) -> str:
    ticket, target, state = inputs.ticket, inputs.target, inputs.state
    targets, terms = inputs.lookup()
    pages, controls, bugs = list[str](), list[str](), list[str]()
    saved = store.PacketPages()
    if conn is not None:
        read = partial(store.read_packet, conn, config, targets, keywords=terms, fit=fit_pages)
        state, result = _read_map(state, partial(read, synced=state.synced))
        if result:
            saved, focused = result, state.kind == "saved" and target.startswith("/")
            wording = ticket if terms.query else None
            pages, controls, bugs = page_details(conn, config, saved, target, wording, focused)
    bodies = (
        (_touched_files(inputs, saved), True),
        (pages, True),
        (chain_lines(saved.impact, brief=True), True),
        (_candidate_rules(state.warning, saved.impact, SECTIONS[4][1], terms.query), False),
        (_fit_rules([saved.notice, *saved.prerequisites], SECTIONS[5][1]), False),
        (controls, False),
        (bugs, False),
    )
    rest = "".join(
        f"\n\n## {title}\n"
        + fence(
            "\n".join(filter(None, lines)) or "None",
            max_lines=RULE_LINES,
            max_chars=size,
            max_bytes=size,
            whole_lines=whole,
        )
        for (title, size), (lines, whole) in zip(SECTIONS[1:], bodies, strict=True)
    )
    footer = state.footer(saved.saved_ms, config)
    if config.repos and all(Path(repo.root) == Path(".") for repo in config.repos):
        footer += " repo-root=."
    return _assemble(ticket, inputs.key, inputs.wording, rest, footer)


def _brief(ticket: Ticket, key: str, wording: bool, room: int) -> str:
    summary = f"{key} {ticket.summary}".strip()
    if not wording or ticket.failed:
        return summary
    state = (
        "Criteria found."
        if ticket.criteria
        else "No formal criteria. Heading example “Acceptance Criteria: Show the summary”"
    )
    header = f"Ticket read. {state}"
    if ticket.criteria and not ticket.claims:
        header += " Leads only."
    if ticket.grant_note:
        header += "\n" + ticket.grant_note
    warning = "Ticket clipped. Read ticket <KEY> for full text."
    comments = ("[Comments omitted]\n" if ticket.partial else "") + ticket.comments
    limit = SECTIONS[0][1]
    summary = mask(summary)[:limit]
    criteria = "Criteria\n" + mask(ticket.cited_criteria())[:limit] if ticket.criteria else ""
    details = "Details\n" + mask(ticket.description)[:limit] if ticket.description else ""
    recent = "Recent comments\n" + mask(comments)[:limit] if comments else ""
    text = "\n".join(
        filter(None, (warning if ticket.partial else "", header, summary, criteria, details, recent))
    )
    safe = evidence_text(text)
    if cap_lines(safe, max_chars=limit, max_bytes=room) == safe:
        return text
    lead = "\n".join(filter(None, (warning, header, cap_lines(summary, 3, 240), criteria)))
    if details and recent:
        lead = evidence_text(lead)
        chars = max(2, limit - len(lead) - 2)
        available = max(6, room - len(lead.encode()) - 2)
        reserve = evidence_text(recent)[: min(200, chars // 2)]
        details = cap_lines(
            evidence_text(details),
            max_chars=chars - len(reserve),
            max_bytes=available - min(available // 2, len(reserve.encode())),
        )
    return "\n".join(filter(None, (lead, details, recent)))


def _assemble(ticket: Ticket, key: str, wording: bool, rest: str, footer: str) -> str:
    """Reserve the five-digit UTF-8 byte count and the CLI newline."""
    title, limit = SECTIONS[0]
    heading = f"## {title}\n"
    room = 24_000 - len(f"{heading}{fence('')}{rest}\n{footer} bytes=00000\n".encode())
    body = (
        heading + fence(_brief(ticket, key, wording, room) or "None", max_chars=limit, max_bytes=room) + rest
    )
    return f"{body}\n{footer} bytes={len(body.encode())}"
