"""Assemble a bounded local briefing for one application."""

import re
import sqlite3
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin

from dokimos.codemap.sync import GitRunner, MapChanged, git, sync_repos
from dokimos.core.config import Repo, WorkspaceConfig
from dokimos.core.sanitize import cap_lines, fence
from dokimos.jira.client import Ticket, read_ticket, ticket_key
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.findings import open_findings_for_page
from dokimos.store.navigation import list_locators, list_route_samples

SECTIONS = (
    ("Ticket & Acceptance Criteria", 1500),
    ("Touched Files", 450),
    ("Impacted Pages & Iframes (with sample URLs)", 600),
    ("Component-to-Backend Chain (repo:path:line)", 1100),
    ("Validation Constraints, Guards & Feature Flags (Edge-Case Seeds)", 850),
    ("Cached Locators (effects unknown)", 500),
    ("Known Open Findings", 350),
)


def _touched_args(key: str) -> tuple[str, ...]:
    grep = f"--grep=(^|[^[:alnum:]]){key}([^[:alnum:]]|$)"
    return ("log", "--extended-regexp", grep, "--format=", "--name-only", "-z", "--relative")


def _touched_repo(repo: Repo, args: tuple[str, ...], git_fn: GitRunner) -> set[str]:
    log = git_fn(Path(repo.root).expanduser(), *args)
    return {f"{repo.id}:{p}" for p in (log or "").split("\0") if p}


def _touched(config: WorkspaceConfig, key: str, run_git: GitRunner | None = None) -> list[str]:
    git_fn = git if run_git is None else run_git
    args = _touched_args(key)
    paths: set[str] = set()
    for repo in config.repos:
        paths.update(_touched_repo(repo, args, git_fn))
    return sorted(paths)


def _matches(conn: sqlite3.Connection, ticket: Ticket) -> list[str]:
    keywords = re.findall(r"[a-zA-Z]\w{2,}", ticket.summary + " " + ticket.criteria)
    query = " OR ".join(f'"{word}"' for word in dict.fromkeys(keywords[:40]))
    return store.keyword_matches(conn, query) if query else []


def packet(
    conn: sqlite3.Connection | None,
    config: WorkspaceConfig,
    target: str,
    paste: str | None = None,
    *,
    sync: Callable[..., store.SyncResult] = sync_repos,
    fetch_ticket: Callable[..., Ticket] = read_ticket,
    run_git: GitRunner | None = None,
    sync_map: bool = True,
    db_path: Path | None = None,
) -> str:
    key = ticket_key(target, config.jira)
    need_ticket = bool(key or paste is not None)
    git_fn = git if run_git is None else run_git
    sync_kwargs: dict[str, object] = {"knowledge": config.knowledge}
    if run_git is not None:
        sync_kwargs["run_git"] = run_git

    def run_sync() -> tuple[str, str]:
        if not sync_map:
            return "saved", ""
        if conn is None:
            return "missing", "[WARN] No saved map. Run /dokimos:map."
        try:
            try:
                stats = sync(conn, config.repos, **sync_kwargs)
            except MapChanged:
                stats = sync(conn, config.repos, **sync_kwargs)
            mapping_str = f"parsed={stats.parsed} reused={stats.reused}"
            warn_str = (
                f"unresolved={stats.unresolved} alias={stats.alias} warnings={stats.warnings}"
                if stats.warnings
                else ""
            )
            return mapping_str, warn_str
        except MapChanged:
            return "fallback", "[WARN] Sources changed during refresh. Using the last saved map."
        except OSError:
            return "fallback", "[WARN] Source folder unavailable. Using the last saved map."

    workers = int(need_ticket) + (len(config.repos) if key else 0)
    if workers:
        args = _touched_args(key) if key else ()
        with ThreadPoolExecutor(max_workers=min(8, workers)) as pool:
            ticket_fut: Future[Ticket] | None = (
                pool.submit(fetch_ticket, key, config.jira, paste) if need_ticket else None
            )
            git_futs = (
                [pool.submit(_touched_repo, repo, args, git_fn) for repo in config.repos] if key else []
            )
            try:
                # SQLite connection stays strictly on the main thread while I/O overlaps in workers.
                mapping, warning = run_sync()
                ticket = ticket_fut.result() if ticket_fut is not None else Ticket(target, "", "", "")
                paths: set[str] = set()
                for fut in git_futs:
                    paths.update(fut.result())
                touched = sorted(paths)
            except BaseException:
                if ticket_fut is not None:
                    ticket_fut.cancel()
                for fut in git_futs:
                    fut.cancel()
                raise
    else:
        mapping, warning = run_sync()
        ticket = Ticket(target, "", "", "")
        touched = []

    if not sync_map:
        if db_path is not None:
            if not db_path.is_file():
                return _render(
                    None,
                    config,
                    ticket,
                    target,
                    key,
                    paste,
                    touched,
                    "missing",
                    "[WARN] No saved map. Run /dokimos:map.",
                    False,
                )
            with db.snapshot(db_path, seconds=1.0) as snap:
                return _render_saved(snap, config, ticket, target, key, paste, touched, "saved", "")
        if conn is None:
            return _render(
                None,
                config,
                ticket,
                target,
                key,
                paste,
                touched,
                "missing",
                "[WARN] No saved map. Run /dokimos:map.",
                False,
            )
        with db.read(conn):
            return _render_saved(conn, config, ticket, target, key, paste, touched, "saved", "")

    if conn is None:
        return _render(
            None,
            config,
            ticket,
            target,
            key,
            paste,
            touched,
            "missing",
            "[WARN] No saved map. Run /dokimos:map.",
            False,
        )
    if mapping != "fallback":
        with db.read(conn):
            return _render(conn, config, ticket, target, key, paste, touched, mapping, warning, True)

    with db.read(conn):
        return _render_saved(conn, config, ticket, target, key, paste, touched, mapping, warning)


def _render_saved(
    conn: sqlite3.Connection,
    config: WorkspaceConfig,
    ticket: Ticket,
    target: str,
    key: str,
    paste: str | None,
    touched: list[str],
    mapping: str,
    warning: str,
) -> str:
    try:
        store.check_workspace(conn, config)
    except store.MapRefreshRequired:
        warn = (
            "[WARN] No compatible saved map. Run /dokimos:map."
            if warning
            else "[WARN] Saved map needs refresh. Run /dokimos:map."
        )
        return _render(
            conn, config, ticket, target, key, paste, touched, mapping if warning else "stale", warn, False
        )
    except (ValueError, OSError, sqlite3.Error):
        warn = "[WARN] No compatible saved map. Run /dokimos:map."
        return _render(
            conn, config, ticket, target, key, paste, touched, mapping if warning else "stale", warn, False
        )
    if warning:
        warning += " Historical results only."
    return _render(conn, config, ticket, target, key, paste, touched, mapping, warning, True)


def _render(
    conn: sqlite3.Connection | None,
    config: WorkspaceConfig,
    ticket: Ticket,
    target: str,
    key: str,
    paste: str | None,
    touched: list[str],
    mapping: str,
    warning: str,
    usable: bool,
) -> str:
    has_map = usable and conn is not None and bool(config.repos)
    targets = touched or (
        _matches(conn, ticket) if has_map and conn is not None and key and not ticket.failed else []
    )
    if not key:
        targets = [target]
    impact = store.compute_impact(conn, config, targets) if has_map and conn is not None else store.Impact()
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
    pages, controls = [], []
    bugs: list[str] = []
    if conn is not None:
        for page in impact.pages:
            route = page.route_pattern
            locators = list_locators(conn, page.page_id)
            frames = sorted({f for f in [page.frame_chain, *(x.frame_chain for x in locators)] if f})
            samples = [
                urljoin(config.app.base_url, "/" + s.lstrip("/")) for s in list_route_samples(conn, route)
            ]
            pages.append(f"{route} {page.reason}")
            if samples or frames:
                pages.append("  " + " ".join([*samples, *frames]))
            if locators:
                controls.append(f"{route}  intents [{', '.join(x.intent for x in locators[:25])}]")
            bugs.extend(
                f"{route} {ident} {title}" for ident, title in open_findings_for_page(conn, page.page_id)
            )
    files = touched
    if key and targets and not touched:
        files = ["Keyword matches only. Impact is tentative.", *dict.fromkeys(targets)]
    bodies = (brief, files, pages, impact.chain, [warning, *impact.rules], controls, bugs)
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
    footer = f"\nmap {mapping} bytes={size}"
    return body + (footer if len(footer) <= 56 else f"\nmap unknown bytes={size}")
