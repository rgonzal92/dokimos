"""Assemble a bounded local briefing for one application."""

import re
import sqlite3
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Literal, NamedTuple
from urllib.parse import urljoin

from dokimos.codemap.sync import GitRunner, MapChanged, git, sync_repos
from dokimos.core import SettingsError
from dokimos.core.config import Repo, WorkspaceConfig
from dokimos.core.sanitize import MAX_LINES, cap_lines, evidence_text, fence
from dokimos.jira.client import Ticket, read_ticket, ticket_key
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.findings import open_findings_for_page
from dokimos.store.navigation import list_locators, list_route_samples

SECTIONS = (
    ("Ticket & Acceptance Criteria", 1500),
    ("Touched Files", 450),
    ("Impacted Pages & Iframes (with sample URLs)", 1000),
    ("Component-to-Backend Chain (repo:path:line)", 1000),
    ("Candidate Rules by Page (Constraints, Conditions & Flags; Edge-Case Seeds)", 850),
    ("Rules and Prerequisites", 1340),
    ("Cached Locators (effects unknown)", 400),
    ("Known Open Findings", 250),
)


def _fit_rules[T](
    lines: list[T], size: int, render: Callable[[list[T]], list[str]] | None = None
) -> list[str]:
    """Keep whole leading rules within `size` and say how many were left out."""
    shown = render or (lambda kept: [str(x) for x in kept])
    lines = [x for x in lines if x]
    for keep in range(min(len(lines), MAX_LINES - 1), -1, -1):
        notice = [f"{len(lines) - keep} more rules: run trace"] if keep < len(lines) else []
        out = [*shown(lines[:keep]), *notice]
        # fence also stops at MAX_LINES lines.
        if len(out) < MAX_LINES and len("\n".join(map(evidence_text, out))) <= size:
            return out
    return []


def _candidate_rules(warning: str, impact: store.Impact, size: int) -> list[str]:
    """Candidate Rules under each shown Page. Higher-ranked Pages keep more of theirs."""
    groups: dict[str, list[str]] = {page.route_pattern: [] for page in impact.pages}
    for route, line in zip(impact.rule_pages, impact.rules, strict=True):
        groups.setdefault(route, []).append(line)
    # Page j's rule i takes turn i + j, so each Page keeps one more rule than the next.
    order = sorted((i + j, j, i) for j, g in enumerate(groups.values()) for i in range(len(g)))
    routes = list(groups)
    turns = [(routes[j], groups[routes[j]][i]) for _, j, i in order]

    def render(kept: list[tuple[str, str]]) -> list[str]:
        out = [warning] if warning else []
        for route in groups:
            if lines := ["  " + x for r, x in kept if r == route]:
                out += [route or "Other matched code", *lines]
        return out

    return _fit_rules(turns, size, render)


def _fit_pages(entries: list[tuple[str, list[str]]], more: tuple[str, ...], size: int) -> list[str]:
    """Keep whole Pages within `size` and list every other affected Page as a Gap."""
    lines: list[str] = []
    for keep in range(len(entries), -1, -1):
        lines = [line for _, page in entries[:keep] for line in page]
        rest = ", ".join([*(route for route, _ in entries[keep:]), *more])
        if rest:
            listed = rest if len(rest) <= 300 else rest[:300].rpartition(", ")[0] + " and others"
            lines.append(f"Gaps: affected Pages not shown ({len(entries) - keep + len(more)}): {listed}")
        if len(evidence_text("\n".join(lines))) <= size:
            break
    return lines


def _touched_args(key: str) -> tuple[str, ...]:
    grep = f"--grep=(^|[^[:alnum:]]){key}([^[:alnum:]]|$)"
    return ("log", "--extended-regexp", grep, "--format=", "--name-only", "-z", "--relative")


def _touched_repo(repo: Repo, args: tuple[str, ...], git_fn: GitRunner) -> set[str]:
    log = git_fn(Path(repo.root).expanduser(), *args)
    return {f"{repo.id}:{p}" for p in (log or "").split("\0") if p}


def _changed_repo(repo: Repo, base: str, git_fn: GitRunner) -> set[str] | None:
    """Files changed since `base`, including uncommitted edits to tracked files.

    None when the repository lacks that commit.
    """
    root = Path(repo.root).expanduser()
    commit = git_fn(root, "rev-parse", "--verify", "--quiet", "--end-of-options", base + "^{commit}")
    if not commit or not commit.strip().isalnum():
        return None
    fork = git_fn(root, "merge-base", commit.strip(), "HEAD")
    if not fork or not fork.strip().isalnum():
        return None
    return _touched_repo(repo, ("diff", "--name-only", "-z", "--relative", fork.strip()), git_fn)


def _touched(config: WorkspaceConfig, key: str, run_git: GitRunner | None = None) -> list[str]:
    git_fn = git if run_git is None else run_git
    args = _touched_args(key)
    paths: set[str] = set()
    for repo in config.repos:
        paths.update(_touched_repo(repo, args, git_fn))
    return sorted(paths)


# Filler words that would match code by chance.
_STOPWORDS = frozenset(
    """about above after again all also and any are because been before being below but can cannot
    could did does doing done down each either even ever every few for from further had has have having
    her here hers him his how into its itself just let like may might more most must need not now off
    once only other our out over own same she should since some such than that the their them then there
    these they this those through too under until upon use used user users very via want was way were
    what when where which while who whom why will with within without would yet you your""".split()
)


def _matches(conn: sqlite3.Connection, ticket: Ticket) -> list[str]:
    """Files whose names or UI Text share words with the whole ticket."""
    text = " ".join((ticket.summary, ticket.criteria, ticket.description))
    words = [w for w in re.findall(r"[a-zA-Z]\w{2,}", text) if w.lower() not in _STOPWORDS]
    query = " OR ".join(f'"{word}"' for word in dict.fromkeys(w.lower() for w in words[:400]))
    return store.keyword_matches(conn, query) if query else []


class _MapState(NamedTuple):
    """Which Source Map a packet used. The footer shows the kind, or the counts of a synced map."""

    kind: Literal["synced", "saved", "fallback", "stale", "missing"]
    warning: str = ""
    counts: str = ""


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
        return _MapState("fallback", "[WARN] Sources changed during refresh. Using the last saved map.")
    except OSError:
        return _MapState("fallback", "[WARN] Source folder unavailable. Using the last saved map.")
    counts = f"unresolved={stats.unresolved} alias={stats.alias} warnings={stats.warnings}"
    warning = counts if stats.warnings else ""
    return _MapState("synced", warning, f"parsed={stats.parsed} reused={stats.reused}")


def _check_saved(
    conn: sqlite3.Connection, config: WorkspaceConfig, fallback: _MapState | None = None
) -> _MapState:
    """Decide whether the saved Source Map can be read: saved, the failed refresh's fallback, or stale."""
    incompatible = "[WARN] No compatible saved map. Run /dokimos:map."
    try:
        store.check_workspace(conn, config)
    except store.MapRefreshRequired:
        refresh = "[WARN] Saved map needs refresh. Run /dokimos:map."
        return _MapState("stale", incompatible if fallback else refresh)
    except (ValueError, OSError, sqlite3.Error):
        return _MapState("stale", incompatible)
    if fallback is None:
        return _MapState("saved")
    return fallback._replace(warning=fallback.warning + " Historical results only.")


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
    need_ticket = bool(key or paste is not None)
    git_fn = git if run_git is None else run_git
    sync_kwargs: dict[str, object] = {"knowledge": config.knowledge}
    if run_git is not None:
        sync_kwargs["run_git"] = run_git

    def run_sync() -> _MapState | None:
        return _sync(source, config, sync, **sync_kwargs) if isinstance(source, sqlite3.Connection) else None

    workers = int(need_ticket) + (len(config.repos) if key or base is not None else 0)
    missing: str | None = None
    if workers:
        args = _touched_args(key) if key else ()
        with ThreadPoolExecutor(max_workers=min(8, workers)) as pool:
            ticket_fut: Future[Ticket] | None = (
                pool.submit(fetch_ticket, key, config.jira, paste) if need_ticket else None
            )
            git_futs: list[Future[set[str] | None]] = [
                pool.submit(_changed_repo, repo, base, git_fn)
                if base is not None
                else pool.submit(_touched_repo, repo, args, git_fn)
                for repo in config.repos
                if key or base is not None
            ]
            try:
                # SQLite connection stays strictly on the main thread while I/O overlaps in workers.
                synced = run_sync()
                ticket = ticket_fut.result() if ticket_fut is not None else Ticket(target, "", "", "")
                paths: set[str] = set()
                absent = []
                for repo, fut in zip(config.repos, git_futs, strict=False):
                    found = fut.result()
                    if found is None:
                        absent.append(repo.id)
                    paths.update(found or ())
                if base is not None:
                    if len(absent) == len(config.repos):
                        raise SettingsError(
                            "No source repository has the --diff base. Fetch it, or pass a branch or "
                            "commit that exists locally."
                        )
                    missing = f"Base not found in {', '.join(absent)}" if absent else ""
                touched = sorted(paths)
            except BaseException:
                if ticket_fut is not None:
                    ticket_fut.cancel()
                for fut in git_futs:
                    fut.cancel()
                raise
    else:
        synced = run_sync()
        ticket = Ticket(target, "", "", "")
        touched = []

    if isinstance(source, Path):
        if not source.is_file():
            return _render(None, config, ticket, target, key, paste, touched, _MISSING, missing)
        with db.snapshot(source, seconds=1.0) as snap:
            state = _check_saved(snap, config)
            return _render(snap, config, ticket, target, key, paste, touched, state, missing)
    with db.read(source):
        if synced is None or synced.kind == "fallback":
            synced = _check_saved(source, config, synced)
        return _render(source, config, ticket, target, key, paste, touched, synced, missing)


def _render(
    conn: sqlite3.Connection | None,
    config: WorkspaceConfig,
    ticket: Ticket,
    target: str,
    key: str,
    paste: str | None,
    touched: list[str],
    map_state: _MapState,
    missing: str | None = None,
) -> str:
    """`missing` is None except for changes since a base; then it names repositories without it."""
    has_map = map_state.kind in ("synced", "saved", "fallback") and conn is not None and bool(config.repos)
    # Pasted text without a key is matched like a ticket.
    wording = bool(key) or paste is not None and missing is None
    targets = touched or (
        _matches(conn, ticket) if has_map and conn is not None and wording and not ticket.failed else []
    )
    if not wording and missing is None:
        targets = [target]
    impact, unread = store.Impact(), ""
    if has_map and conn is not None:
        try:
            entries = store.read_declarations(conn, config)
        except (ValueError, OSError):
            entries, unread = [], "Declarations unreadable. Run trace."
        ranked = wording and not touched
        impact = store.compute_impact(conn, config, targets, declared=entries, ranked=ranked)
    brief = []
    if (key or paste is not None) and not ticket.failed:
        state = (
            "Criteria found."
            if ticket.criteria
            else "No formal criteria. Heading example “Acceptance Criteria: Show the summary”"
        )
        brief.append(f"Ticket read. {state}")
    brief.append(cap_lines(f"{key} {ticket.summary}".strip(), 3, 240))
    for label, body, limit in (
        ("Criteria", ticket.criteria, 670),
        ("Details", ticket.description, 300),
        ("Recent comments", ticket.comments, 200),
    ):
        if body:
            brief.append(f"{label}\n{cap_lines(body, 24, limit)}")
    shown: list[tuple[str, list[str]]] = []
    controls: list[str] = []
    bugs: list[str] = []
    if conn is not None:
        for page in impact.pages:
            route = page.route_pattern
            locators = list_locators(conn, page.page_id)
            frames = sorted({f for f in [page.frame_chain, *(x.frame_chain for x in locators)] if f})
            samples = [
                urljoin(config.app.base_url, "/" + s.lstrip("/")) for s in list_route_samples(conn, route)
            ]
            component = f" · component {page.component}" if page.component else ""
            reason = "" if page.reason == route else f" {page.reason}"
            shown.append((route, [f"{route}{reason}{component}"]))
            if samples or frames:
                shown[-1][1].append("  " + " ".join([*samples, *frames]))
            if locators:
                controls.append(f"{route}  intents [{', '.join(x.intent for x in locators[:25])}]")
            bugs.extend(
                f"{route} {ident} {title}" for ident, title in open_findings_for_page(conn, page.page_id)
            )
    files = [*touched, missing or ""]
    if wording and targets and not touched:
        files = ["Keyword matches only. Impact is tentative.", *dict.fromkeys(targets)]
    rules = _candidate_rules(map_state.warning, impact, SECTIONS[4][1])
    prerequisites = _fit_rules([unread, *impact.prerequisites], SECTIONS[5][1])
    pages = _fit_pages(shown, impact.more, SECTIONS[2][1])
    bodies = (brief, files, pages, impact.chain, rules, prerequisites, controls, bugs)
    body = "\n\n".join(
        f"## {title}\n"
        + fence(
            "\n".join(filter(None, lines)) or "None",
            max_chars=size,
            whole_lines=lines is pages or lines is impact.chain,
        )
        for (title, size), lines in zip(SECTIONS, bodies, strict=True)
    )
    size = len(body.encode())
    return f"{body}\nmap {map_state.counts or map_state.kind} bytes={size}"
