"""Assemble a bounded local briefing for one application."""

import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal, NamedTuple

from dokimos.codemap import map_metadata
from dokimos.codemap.sync import GitListingError, GitRunner, MapChanged, git, sync_repos, untracked_sources
from dokimos.core import SettingsError
from dokimos.core.config import Repo, WorkspaceConfig
from dokimos.core.sanitize import MAX_LINES, cap_lines, evidence_text, fence, mask, shown
from dokimos.jira.client import Ticket, read_ticket, ticket_key
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.findings import finding_route, open_findings_for_page
from dokimos.store.navigation import TEST_PREVIEW, Spec, existing_tests, page_hints
from dokimos.surface import CAPABILITIES, browser_settings

SECTIONS = (
    ("Ticket & Acceptance Criteria", 2700),
    ("Touched Files", 400),
    ("Impacted Pages & Iframes (with sample URLs)", store.Impact.PAGE_BUDGET + TEST_PREVIEW),
    ("Component-to-Backend Chain (repo:path:line)", 850),
    ("Candidate Rules by Page (Constraints, Conditions & Edge-Case Seeds)", 680),
    ("Rules and Prerequisites", 1340),
    ("Cached Locators (effects unknown)", 320),
    ("Known Open Findings", 250),
)


def _fit_rules[T](
    lines: list[T], size: int, render: Callable[[list[T]], list[str]] | None = None
) -> list[str]:
    """Keep whole leading rules within `size` and say how many were left out."""
    shown = render or (lambda kept: [str(x) for x in kept])
    lines = [x for x in lines if x]
    for keep in range(min(len(lines), MAX_LINES - 1), -1, -1):
        notice = [f"Notice: {len(lines) - keep} more rules: run trace"] if keep < len(lines) else []
        out = [*shown(lines[:keep]), *notice]
        # fence also stops at MAX_LINES lines.
        if len(out) < MAX_LINES and len("\n".join(map(evidence_text, out)).encode()) <= size:
            return out
    return []


def _candidate_rules(warning: str, impact: store.Impact, size: int, query: str) -> list[str]:
    """Candidate Rules under each shown Page. Higher-ranked Pages keep more of theirs."""
    terms = store.words(query) - {"or"}
    groups: dict[str, list[str]] = {page.route_pattern: [] for page in impact.pages}
    sources = impact.rule_sources or (("", "", ""),) * len(impact.rules)
    turns = []
    for route, line, (kind, control, path) in zip(impact.rule_pages, impact.rules, sources, strict=True):
        group = groups.setdefault(route, [])
        priority = kind in {"disabled", "hidden", "readOnly", "field"}
        named = len(terms & store.words(control))
        context = len(terms & (store.words(path.rsplit(".", 1)[0]) | store.words(route)))
        turns.append((not (priority and (named or context)), -named if priority else 0, route, len(group)))
        group.append(line)
    routes = {route: j for j, route in enumerate(groups)}
    turns.sort(key=lambda rank: (rank[0], rank[1], routes[rank[2]] + rank[3], routes[rank[2]]))
    selected = [(route, groups[route][i]) for _, _, route, i in turns]

    def render(kept: list[tuple[str, str]]) -> list[str]:
        out = [warning] if warning else []
        for route in groups:
            if lines := ["  " + x for r, x in kept if r == route]:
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


# Filler words that would match code by chance.
_STOPWORDS = frozenset(
    """about above after again all also and any are because been before being below but can cannot
    could did does doing done down each either even ever every few for from further had has have having
    her here hers him his how into its itself just let like may might more most must need not now off
    once only other our out over own same she should since some such than that the their them then there
    these they this those through too under until upon use used user users very via want was way were
    what when where which while who whom why will with within without would yet you your""".split()
)


def _keywords(ticket: Ticket) -> tuple[str, tuple[str, ...]]:
    """Keep literal names and phrases separate from the ranked file search."""
    text = mask("\n".join((ticket.summary, ticket.criteria, ticket.description)))
    named = re.findall(r"""["“‘'`]([\w -]{1,80})["”’'`]""", text)
    named += re.findall(r"\b(?:and|or)\s+([A-Z]\w*)", text)
    routes = re.compile(r"(?<![\w:/])/(?!/)[\w:/-]+")
    named += routes.findall(text)
    text = routes.sub(" ", text)
    named += re.findall(r"\b[A-Z]\w+(?: [a-z]\w+){1,4}", text)
    words = [w for w in re.findall(r"[a-zA-Z]\w{2,}", text) if w.lower() not in _STOPWORDS]
    terms = dict.fromkeys(w.lower() for w in words[:400])
    query = " OR ".join(f'"{w}"' for w in terms)
    return query, tuple(dict.fromkeys([*named[:100], *terms]))


class _MapState(NamedTuple):
    """Which Source Map a packet used. The footer shows the kind, or the counts of a synced map."""

    kind: Literal["synced", "saved", "fallback", "stale", "missing"]
    warning: str = ""
    counts: str = ""
    synced: store.SyncResult | None = None

    def footer(self, saved_ms: int | None, cfg: WorkspaceConfig) -> str:
        return (
            f"map {self.counts or self.kind} {map_metadata(saved_ms)} {CAPABILITIES} {browser_settings(cfg)}"
            f"{cfg.map.changed_limits()}"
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


def _read_map(
    conn: sqlite3.Connection,
    config: WorkspaceConfig,
    state: _MapState,
    targets: list[str],
    query: str,
    names: tuple[str, ...],
) -> tuple[_MapState, store.PacketMap | None]:
    try:
        result = store.read_packet(conn, config, targets, query=query, names=names, synced=state.synced)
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


def packet(
    source: sqlite3.Connection | Path,
    config: WorkspaceConfig,
    target: str | None,
    paste: str | None = None,
    *,
    base: str | None = None,
    sync: Callable[..., store.SyncResult] = sync_repos,
    fetch_ticket: Callable[..., Ticket] = read_ticket,
    run_git: GitRunner | None = None,
) -> str:
    """Brief `target` or the changes since `base`; a connection is synced first, a file only read."""
    if base is not None:
        target = f"changes since {base}"
    if target is None:
        raise ValueError("Expected a target or a base")
    key = "" if base is not None else ticket_key(target, config.jira)
    # Pasted text without a key is matched like a ticket.
    need_ticket = bool(key or paste is not None)
    git_fn = git if run_git is None else run_git
    sync_kwargs: dict[str, object] = {"knowledge": config.knowledge}
    if run_git is not None:
        sync_kwargs["run_git"] = run_git

    if base is not None and not config.repos:
        raise SettingsError("Configure a source repository before using --diff.")
    repos = config.repos if key or base is not None else ()
    pool = ThreadPoolExecutor(max_workers=8)
    try:
        ticket_fut = pool.submit(fetch_ticket, key, config.jira, paste) if need_ticket else None
        git_futs = [(repo, pool.submit(_git_paths, repo, key, base, git_fn)) for repo in repos]
        # SQLite connection stays strictly on the main thread while I/O overlaps in workers.
        synced = (
            _MapState("saved") if isinstance(source, Path) else _sync(source, config, sync, **sync_kwargs)
        )
        ticket = ticket_fut.result() if ticket_fut else Ticket(target, "", "", "")
        paths: set[str] = set()
        gaps = []
        for repo, fut in git_futs:
            found, problem = fut.result()
            paths.update(found)
            if problem:
                gaps.append((shown(repo.id), problem))
    finally:
        pool.shutdown(cancel_futures=True)
    if base is not None and len(gaps) == len(repos):
        raise SettingsError(
            "No complete --diff comparison. Fetch the base or check repository access and retry. "
            + " ".join(_git_gaps(gaps))
        )
    touched = sorted(paths) if need_ticket or base is not None else None

    wording = base is None and need_ticket
    if isinstance(source, Path):
        if not source.is_file():
            return _render(None, config, ticket, target, key, wording, touched, _MISSING, gaps)
        with db.snapshot(source, seconds=1.0) as snap:
            return _render(snap, config, ticket, target, key, wording, touched, synced, gaps)
    with db.read(source):
        return _render(source, config, ticket, target, key, wording, touched, synced, gaps)


def saved_context(conn: sqlite3.Connection, config: WorkspaceConfig, target: str) -> str:
    """Render a route, symbol or file using only the caller's read-only snapshot."""
    return _render(conn, config, Ticket(target, "", "", ""), target, "", False, None, _MapState("saved"))


def _rank_tests(
    indexed: list[tuple[int, list[Spec]]], summary: str, details: str, impact: store.Impact
) -> list[tuple[int, Spec]]:
    ignored = _STOPWORDS | {"show", "change", "check", "find"}
    terms = store.words(re.sub(r"\b[A-Z][A-Z0-9_]*-\d+\b", "", summary)) - ignored
    context = store.words(details) - ignored - terms
    candidates = [
        (i, spec, store.words(spec.title))
        for i, (_, pairs) in enumerate(indexed)
        for spec in pairs
        if spec.title != "[withheld]"
    ]
    frequency = Counter(term for *_, words in candidates for term in words)
    routes = [store.words(page.route_pattern) for page in impact.pages]
    ranked = []
    for i, spec, words in candidates:
        words = {w for w in words if len(w) > 2}
        score = sum(1 / frequency[w] for w in sorted(words & terms))
        score += sum(0.25 / frequency[w] for w in sorted(words & context))
        score += len(terms & store.words(spec.file.rsplit("/", 1)[-1]))
        score += len(terms & routes[i])
        ranked.append((-score, i, spec.file, spec.line, spec))
    first: dict[tuple[str, str], tuple[int, Spec]] = {}
    rest = []
    for _, i, _, _, spec in sorted(ranked):
        file = spec.repo, spec.file
        if file in first:
            rest.append((i, spec))
        else:
            first[file] = i, spec
    return [*first.values(), *rest]


def _test_previews(
    conn: sqlite3.Connection, impact: store.Impact, ticket: Ticket | None, focused: bool
) -> list[str]:
    indexed = [existing_tests(conn, page.page_id) for page in impact.pages]
    counts = [
        f"\n  Existing Tests ({count})" if count else " · Existing Tests (0 indexed)" for count, _ in indexed
    ]
    omitted = [count for count, _ in indexed]
    marker = " …"
    room = TEST_PREVIEW - sum(
        len((label + (marker if count else "")).encode())
        for label, count in zip(counts, omitted, strict=True)
    )
    ranked = _rank_tests(
        indexed,
        ticket.summary if ticket else "",
        " ".join((ticket.criteria, ticket.description)) if ticket else "",
        impact,
    )
    reserve = (
        [
            len(evidence_text(f"; {spec.label(True)} [title omitted]").encode())
            for i, spec in ranked[:3]
            if i == 0
        ]
        if focused
        else []
    )
    for n, (i, spec) in enumerate(ranked):
        separator = " " if omitted[i] == indexed[i][0] else "; "
        entry = evidence_text(f"{separator}{spec.label(focused)} — {spec.title}")
        if focused and spec.line and len(entry.encode()) + sum(reserve[n + 1 :]) > room:
            entry = evidence_text(f"{separator}{spec.label(True)} [title omitted]")
        size = len(entry.encode())
        if size <= room:
            counts[i] += entry
            room -= size
            omitted[i] -= 1
    return [label + (marker if count else "") for label, count in zip(counts, omitted, strict=True)]


def _page_details(
    conn: sqlite3.Connection,
    config: WorkspaceConfig,
    impact: store.Impact,
    target: str,
    ticket: Ticket | None,
    focused: bool,
) -> tuple[list[str], list[str], list[str]]:
    selected = finding_route(conn, mask(target)) if target.startswith("/") and "#" in target else None
    lines = impact.page_lines()
    room = impact.PAGE_BUDGET - len(evidence_text("\n".join(lines)).encode())
    controls: list[str] = []
    bugs: list[str] = []
    more = False
    regressed = 0
    for i, (page, preview) in enumerate(
        zip(impact.pages, _test_previews(conn, impact, ticket, focused), strict=True)
    ):
        route = page.route_pattern
        lines[i] += preview
        hints, locators, lost = page_hints(conn, page.page_id, route, page.frame_chain, config.app.base_url)
        regressed += lost
        if hints:
            extra = "\n  " + " ".join(hints)
            if (size := len(evidence_text(extra).encode())) <= room:
                lines[i] += extra
                room -= size
        if locators:
            controls.extend((route, *locators))
        if selected and selected.partition("#")[0] == route:
            route = selected
        rows = open_findings_for_page(conn, route, 6)
        more |= len(rows) > 5
        bugs.extend(" ".join(f"{route} {r['finding_id']} {r['title']}".split()) for r in rows[:5])
    if more or len(evidence_text("\n".join(bugs)).encode()) > SECTIONS[-1][1]:
        bugs.insert(0, "Findings omitted. Run finding list --route <path>")
    if regressed:
        controls.insert(0, f"Warning: a11y_regressed={regressed} (saved role or accessible name unavailable)")
    return lines, controls, bugs


def _render(
    conn: sqlite3.Connection | None,
    config: WorkspaceConfig,
    ticket: Ticket,
    target: str,
    key: str,
    wording: bool,
    touched: list[str] | None,
    map_state: _MapState,
    gaps: list[tuple[str, str]] | None = None,
) -> str:
    targets = touched if touched is not None else [target]
    query, names = _keywords(ticket) if wording and not ticket.failed else ("", ())
    result = None
    if conn is not None and (config.repos or map_state.kind != "synced"):
        map_state, result = _read_map(conn, config, map_state, targets, query, names)
    impact = result.impact if result else store.Impact()
    focused = map_state.kind == "saved" and target.startswith("/")
    pages, controls, bugs = (
        _page_details(conn, config, impact, target, ticket if query else None, focused)
        if conn and result
        else ([], [], [])
    )
    touched = [shown(p) for p in touched or ()]
    files: list[str] = []
    if result and result.keyword:
        files.append("Keyword matches only. Impact is tentative.")
        if result.more_matches:
            files.append("Gap: additional keyword matches omitted")
        label = ["Git paths without Page matches"] if touched else []
        touched = [*map(shown, result.targets), *label, *touched]
    room = SECTIONS[1][1] - len("\n".join([*files, "Additional lines omitted.\n…"]).encode())
    files.extend(_git_gaps(gaps or [], room))
    files.extend(touched)
    rules = _candidate_rules(map_state.warning, impact, SECTIONS[4][1], query)
    prerequisites = _fit_rules([result.notice if result else "", *impact.prerequisites], SECTIONS[5][1])
    bodies = (files, pages, impact.chain, rules, prerequisites, controls, bugs)
    rest = "".join(
        f"\n\n## {title}\n"
        + fence(
            "\n".join(filter(None, lines)) or "None",
            max_bytes=size,
            whole_lines=lines is files or lines is pages or lines is impact.chain,
        )
        for (title, size), lines in zip(SECTIONS[1:], bodies, strict=True)
    )
    footer = map_state.footer(result.saved_ms if result else None, config)
    if config.repos and all(Path(repo.root) == Path(".") for repo in config.repos):
        footer += " repo-root=."
    return _assemble(ticket, key, wording, rest, footer)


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
        left = max(2, limit - len(evidence_text(lead)) - 2)
        reserve = min(len(recent), 200, left // 2)
        details = cap_lines(details, max_chars=left - reserve)
    return "\n".join(filter(None, (lead, details, recent)))


def _assemble(ticket: Ticket, key: str, wording: bool, rest: str, footer: str) -> str:
    """Reserve the four-digit UTF-8 byte count and the CLI newline."""
    title, limit = SECTIONS[0]
    heading = f"## {title}\n"
    room = 7500 - len(f"{heading}{fence('')}{rest}\n{footer} bytes=0000\n".encode())
    body = (
        heading + fence(_brief(ticket, key, wording, room) or "None", max_chars=limit, max_bytes=room) + rest
    )
    return f"{body}\n{footer} bytes={len(body.encode())}"
