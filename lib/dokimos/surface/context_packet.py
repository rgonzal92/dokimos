"""Assemble a bounded local briefing for one application."""

import re
import sqlite3
from pathlib import Path
from urllib.parse import urljoin

from dokimos.codemap.impact import Impact, compute_impact
from dokimos.codemap.sync import MapChanged, git, sync_repos
from dokimos.core.config import WorkspaceConfig
from dokimos.core.sanitize import cap_lines, fence
from dokimos.jira.client import Ticket, read_ticket, ticket_key
from dokimos.store.navigation import list_locators

SECTIONS = (
    ("Ticket & Acceptance Criteria", 1500),
    ("Touched Files", 450),
    ("Impacted Pages & Iframes (with sample URLs)", 600),
    ("Component-to-Backend Chain (repo:path:line)", 1100),
    ("Validation Constraints, Guards & Feature Flags (Edge-Case Seeds)", 850),
    ("Cached Locators & Macros (effects unknown)", 500),
    ("Known Open Findings", 350),
)


def _touched(config: WorkspaceConfig, key: str) -> list[str]:
    paths: set[str] = set()
    for repo in config.repos:
        log = git(
            Path(repo.root).expanduser(),
            "log",
            "--extended-regexp",
            f"--grep=(^|[^[:alnum:]]){key}([^[:alnum:]]|$)",
            "--format=",
            "--name-only",
            "-z",
            "--relative",
            "--",
            ".",
        )
        paths.update(f"{repo.id}:{p}" for p in (log or "").split("\0") if p)
    return sorted(paths)


def _matches(conn: sqlite3.Connection, ticket: Ticket) -> list[str]:
    keywords = re.findall(r"[a-zA-Z]\w{2,}", ticket.summary + " " + ticket.criteria)
    query = " OR ".join(f'"{word}"' for word in dict.fromkeys(keywords[:40]))
    if not query:
        return []
    return [
        r[0]
        for r in conn.execute(
            """SELECT repo_id||':'||rel_path FROM code_fts
        JOIN code_nodes ON node_id=code_fts.rowid
        WHERE code_fts MATCH ? AND kind NOT IN ('unresolved','function') ORDER BY rank LIMIT 12""",
            (query,),
        )
    ]


def packet(conn: sqlite3.Connection, config: WorkspaceConfig, target: str, paste: str | None = None) -> str:
    try:
        try:
            stats = sync_repos(conn, config.repos, knowledge=config.knowledge)
        except MapChanged:
            stats = sync_repos(conn, config.repos, knowledge=config.knowledge)
        mapping = f"parsed={stats['parsed']} reused={stats['reused']}"
        warning = (
            " ".join(f"{k}={stats[k]}" for k in ("unresolved", "alias", "warnings"))
            if stats["warnings"]
            else ""
        )
    except MapChanged:
        mapping = "fallback"
        warning = "[WARN] Sources changed during refresh. Using the last saved map."
    except OSError:
        mapping = "fallback"
        warning = "[WARN] Source folder unavailable. Using the last saved map."
    key = ticket_key(target, config.jira)
    ticket = read_ticket(key, config.jira, paste) if key or paste is not None else Ticket(target, "", "", "")
    touched = _touched(config, key) if key else []
    if mapping != "fallback":
        return _render(conn, config, ticket, target, key, paste, touched, mapping, warning, True)

    from dokimos.codemap.graph import check_workspace

    previous = conn.row_factory
    conn.execute("BEGIN")
    try:
        conn.row_factory = None
        try:
            check_workspace(conn, config)
        except (ValueError, OSError, sqlite3.Error):
            warning = "[WARN] No compatible saved map. Run /dokimos:map."
            usable = False
        else:
            warning += " Historical results only."
            usable = True
        conn.row_factory = sqlite3.Row
        return _render(conn, config, ticket, target, key, paste, touched, mapping, warning, usable)
    finally:
        conn.row_factory = previous
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def _render(
    conn: sqlite3.Connection,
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
    targets = touched or (_matches(conn, ticket) if usable and key and not ticket.failed else [])
    if not key:
        targets = [target]
    impact = compute_impact(conn, targets) if usable else Impact([], [], [], {})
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
    for page in map(dict, impact.pages):
        route, page_id = page["route_pattern"], page["page_id"]
        locators = list_locators(conn, page_id)
        frames = sorted({f for f in [page["frame_chain"], *(x.frame_chain for x in locators)] if f})
        samples = [
            urljoin(config.app.base_url, "/" + r[0].lstrip("/"))
            for r in conn.execute(
                """SELECT sample_path FROM route_samples WHERE route_pattern=?
                   ORDER BY updated_ms DESC,sample_path LIMIT 2""",
                (route,),
            )
        ]
        pages.append(f"{route} {impact.reasons[page_id]}")
        if samples or frames:
            pages.append("  " + " ".join([*samples, *frames]))
        macros = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM nav_macros WHERE target_page_id=? ORDER BY name", (page_id,)
            )
        ]
        if locators or macros:
            names = ", ".join(x.intent for x in locators[:25])
            controls.append(f"{route}  intents [{names}]  macros [{', '.join(macros)}]")
        bugs.extend(
            f"{route} {ident} {title}"
            for ident, title in conn.execute(
                """SELECT finding_id,title FROM findings WHERE page_id=? AND status='OPEN'
                   ORDER BY last_seen_ms DESC LIMIT 5""",
                (page_id,),
            )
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
