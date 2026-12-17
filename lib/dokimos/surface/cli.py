"""Workspace commands. All state belongs to the current application directory."""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING

from dokimos import __version__
from dokimos.core import SettingsError
from dokimos.store import db
from dokimos.surface import build_info

if TYPE_CHECKING:
    from dokimos.core.config import WorkspaceConfig

WORK = Path(".dokimos")
CONFIG = WORK / "config.toml"
DATABASE = WORK / "state.db"


def _exclude_workspace() -> None:
    git = shutil.which("git")
    if not git:
        print("Warning: Git unavailable. Keep .dokimos/ out of version control.", file=sys.stderr)
        return
    result = subprocess.run(  # noqa: S603 - fixed read-only Git arguments
        [git, "rev-parse", "--git-path", "info/exclude"], capture_output=True, text=True, timeout=2
    )
    if result.returncode:
        print("Warning: No Git repository found. Keep .dokimos/ private.", file=sys.stderr)
        return
    exclude = Path(result.stdout.rstrip("\n"))
    exclude.parent.mkdir(parents=True, exist_ok=True)
    if exclude.is_symlink() or exclude.parent.is_symlink():
        raise ValueError("Cannot safely update Git exclusions")
    with exclude.open("a+b") as stream:
        stream.seek(0)
        content = stream.read()
        if b".dokimos/" not in content.splitlines():
            stream.write(b"\n.dokimos/\n")


def _init() -> None:
    _exclude_workspace()
    WORK.mkdir(mode=0o700, exist_ok=True)
    template = Path(__file__).parents[1] / "config.example.toml"
    if not CONFIG.is_file():
        with CONFIG.open("xb") as stream:
            stream.write(template.read_bytes())
    with closing(db.connect(DATABASE)):
        print("Workspace ready. Review .dokimos/config.toml before the doctor check.")


def _browser_available(channel: str, executable: str | None) -> bool:
    if executable:
        return shutil.which(os.path.expanduser(executable)) is not None
    candidates = {
        "chrome": ("google-chrome", "google-chrome-stable", "/opt/google/chrome/chrome"),
        "msedge": ("microsoft-edge", "microsoft-edge-stable", "/opt/microsoft/msedge/msedge"),
    }
    return any(shutil.which(name) for name in candidates[channel])


def _jira_status(live: bool, timeout: int) -> None:
    if not (acli := shutil.which("acli")):
        print("WARN  Jira unavailable. Missing acli.")
    elif not live:
        print("OK  acli present, authentication unchecked")
    else:
        try:
            result = subprocess.run(  # noqa: S603 - fixed status query
                [acli, "auth", "status"], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout
            )
            print("WARN  Jira status command failed" if result.returncode else "OK  acli authentication")
        except subprocess.TimeoutExpired:
            print(f"WARN  Jira status timed out after {timeout} seconds")
        except OSError:
            print("WARN  Cannot run acli")


def _audit() -> int:
    try:
        files, pages, controls, hits, repairs = db.inventory(DATABASE)
    except FileNotFoundError:
        status = "missing"
    except PermissionError:
        status = "denied"
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 255
        status = "busy" if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) else "unreadable"
    except (OSError, ValueError):
        status = "unsupported"
    else:
        print(
            f"version={__version__} status=readable files={files} pages={pages} "
            f"controls={controls} hits={hits} repairs={repairs}"
        )
        return 0
    print(f"version={__version__} status={status}")
    return 1


def _doctor(live: bool = False) -> int:
    print(build_info())
    timeout = 5
    checks = {
        "Python 3.12+": sys.version_info >= (3, 12),
        "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1": os.environ.get("PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD") == "1",
    }
    # Loading the pure Python GraphQL parser dominates startup. The install test also imports it.
    checks["graphql package"] = find_spec("graphql") is not None
    for name in ("msgspec", "blake3", "ast_grep_py", "playwright", "cryptography", "truststore"):
        try:
            import_module(name)
            checks[name] = True
        except (ImportError, OSError):
            checks[name] = False

    try:
        from dokimos.browser.auth import private_dir
        from dokimos.core.config import load_config

        try:
            private_dir()
        except (ValueError, PermissionError) as exc:
            checks[str(exc)] = False
        config = load_config(CONFIG)
        timeout = config.jira.auth_timeout_seconds
        checks[str(CONFIG)] = True
        checks["System browser"] = _browser_available(config.browser.channel, config.browser.executable_path)
        if config.browser.shared:
            from dokimos.browser.registry import require_native

            try:
                require_native(config)
                checks["Shared browser configured. Later sessions can see earlier work."] = True
            except ValueError as exc:
                checks[str(exc)] = False
        else:
            checks["Per-connection browser (default)"] = True
        for index, repo in enumerate(config.repos, 1):
            checks[f"Source folder {index}"] = Path(repo.root).expanduser().is_dir()
    except SettingsError as exc:
        checks[str(exc)] = False
    except (OSError, ValueError, ImportError):
        checks[f"Check {CONFIG}. Run /dokimos:setup or use the launcher with 'init'."] = False
    try:
        with closing(db.connect(DATABASE)) as conn, db.write(conn):
            conn.execute("SELECT 1 FROM findings_fts LIMIT 1")
        checks["SQLite WAL and search"] = True
    except (sqlite3.Error, OSError):
        checks["SQLite WAL and search"] = False
    for label, ok in checks.items():
        print("OK " if ok else "FAIL ", label)
    _jira_status(live, timeout)
    return int(not all(checks.values()))


def _finding(args: argparse.Namespace) -> int:
    from dokimos.core.models import Finding
    from dokimos.core.sanitize import fence
    from dokimos.store import findings

    with closing(db.connect(DATABASE)) as conn:
        if args.action == "add":
            finding = Finding(**{name: getattr(args, name) for name in Finding.__struct_fields__})
            with db.write(conn):
                finding_id = findings.add_finding(conn, finding)
            print(finding_id)
        elif args.action == "show":
            row = findings.get_finding(conn, args.id)
            if row is None:
                print("Finding not found.", file=sys.stderr)
                return 1
            print(fence("\n".join(f"{k}: {row[k]}" for k in row.keys() if row[k] is not None)))
        else:
            rows = (
                findings.search_findings(conn, args.search) if args.search else findings.list_findings(conn)
            )
            lines = [
                f"{r['finding_id']} {r['status']} {r['severity']} {r['route']} {r['title']}" for r in rows
            ]
            print(fence("\n".join(lines)) if lines else "No findings.")
    return 0


def _map(args: argparse.Namespace, cfg: WorkspaceConfig) -> int:
    from dokimos.core.sanitize import fence
    from dokimos.store import codemap_store as store
    from dokimos.surface.map_report import breakdown, history_line, warning_page

    repos = [r.id for r in cfg.repos]
    if args.action == "unresolved":
        with db.snapshot(DATABASE) as saved:
            generation, _ = store.check_workspace(saved, cfg)
            if args.files:
                print(
                    warning_page(saved, repos, generation, args.source, args.reason, args.after, args.details)
                )
            else:
                rows = breakdown(saved, repos, args.source)
                print(fence("\n".join(rows), max_lines=len(rows), max_chars=30000))
        return 0

    with closing(db.connect(DATABASE)) as conn:
        from dokimos.codemap.sync import sync_repos
        from dokimos.core.sanitize import shown

        stats = sync_repos(conn, cfg.repos, args.full, cfg.knowledge)
        refreshed = stats.pop("history_refreshed")
        lines = [" ".join(f"{k}={v}" for k, v in stats.items())]
        if stats.get("knowledge_gaps"):
            gaps = store.read_meta_json(conn, "knowledge:gaps", [])
            for gap in gaps[:5]:
                key, reason = (gap, "check declaration") if isinstance(gap, str) else gap
                if reason not in {
                    "missing file",
                    "unsafe file",
                    "stale line or digest",
                    "invalid record",
                    "unindexed source",
                }:
                    reason = "check declaration"
                lines.append(f"Declaration {shown(key)} rejected ({reason})")
            if len(gaps) > 5:
                lines.append(f"{len(gaps) - 5} additional declaration gaps.")
        for index, repo in enumerate(cfg.repos[:20], 1):
            files, nodes = conn.execute(
                """SELECT (SELECT count(*) FROM indexed_files WHERE repo_id=?),
                (SELECT count(*) FROM code_nodes WHERE repo_id=?)""",
                (repo.id, repo.id),
            ).fetchone()
            lines.append(f"Source {index} files={files} nodes={nodes}")
        if len(cfg.repos) > 20:
            lines.append(f"{len(cfg.repos) - 20} additional source summaries omitted.")
        lines.extend(breakdown(conn, repos))
        lines.append("Top routes by 30-day file changes")
        lines.append(history_line(conn, refreshed))
        lines.extend(
            f"{route} {count}"
            for route, count in conn.execute(
                """SELECT DISTINCT route_pattern,churn_30d FROM pages JOIN page_nodes USING(page_id)
               ORDER BY churn_30d DESC,route_pattern LIMIT 10"""
            )
        )
        body = "\n".join(lines) or "No matches. Run /dokimos:map or use the launcher with 'map sync'."
        print(fence(body, max_lines=max(1, len(lines)), max_chars=30000))
    return 0


def main(prog: str = "dokimos") -> int:
    start = time.monotonic()
    os.environ.setdefault("PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD", "1")
    parser = argparse.ArgumentParser(prog=prog)
    commands = parser.add_subparsers(dest="command", required=True)

    def group(name: str, help_text: str) -> argparse._SubParsersAction[argparse.ArgumentParser]:
        return commands.add_parser(name, help=help_text).add_subparsers(dest="action", required=True)

    commands.add_parser("init", help="Prepare local settings and storage")
    commands.add_parser("audit", help="Inspect local map and control totals without changing project data")
    commands.add_parser(
        "pdf-check",
        help="Check one exported PDF privately in your terminal",
        description="Use a local terminal. Enter the file and optional label at hidden prompts.",
    )
    commands.add_parser("doctor", help="Check the local installation").add_argument(
        "--jira", action="store_true", help="Also check Jira authentication"
    )
    commands.add_parser("mcp", help="Serve the browser tools over standard input and output")
    mapping = group("map", "Index application source")
    sync = mapping.add_parser(
        "sync",
        help="Refresh changed files",
        description=(
            "Hash eligible local sources and reuse unchanged parses. Both modes skip node_modules. "
            "Aliases use local tsconfig.json or jsconfig.json. Git omits ignored untracked targets. "
            "Unmapped package imports are external. Local re-exports can warn. "
            "Warnings are unresolved links plus alias failures. "
            "30-day file changes use saved Git history on unchanged syncs. Check its age and availability."
        ),
    )
    sync.add_argument(
        "--full", action="store_true", help="Reparse all eligible files and refresh Git history"
    )
    warnings = mapping.add_parser("unresolved", help="Read saved warning counts or files")
    warnings.add_argument(
        "--source", type=int, required=True, help="Source number in settings, starting at 1"
    )
    warnings.add_argument(
        "--files", action="store_true", help="List counts by relative file, hiding sensitive names"
    )
    warnings.add_argument(
        "--details",
        action="store_true",
        help="Show saved import targets with --files, hiding sensitive names",
    )
    warnings.add_argument("--reason", help="Exact reason label with --files, e.g. 'no local target'")
    warnings.add_argument("--after", help="Continue the same --files lookup with the printed value")
    find = commands.add_parser("find", help="Find a saved feature")
    find.add_argument("target")
    find.add_argument("--gaps")
    trace = commands.add_parser("trace", help="Explain a saved route, setting, criterion or proof")
    trace.add_argument("target", nargs="?")
    trace.add_argument("--focus")
    trace.add_argument("--gaps")
    choices = trace.add_mutually_exclusive_group()
    choices.add_argument("--setting", help="Trace an application setting, such as a feature flag")
    choices.add_argument("--criterion")
    choices.add_argument("--cite")
    trace.add_argument("--page", type=int)
    record = group("knowledge", "Propose workspace evidence").add_parser("record")
    record.add_argument("file", type=Path)
    impact = commands.add_parser(
        "impact",
        help="Find affected pages and rules",
        description=(
            "Find affected pages and rules. Saved 30-day file changes can affect ordering. "
            "Check the saved time and Git history availability."
        ),
    )
    impact.add_argument("target")
    impact.add_argument("--top", type=int, default=10)
    context = commands.add_parser("context", help="Summarize a ticket, route or symbol")
    context.add_argument("target")
    context.add_argument("--paste", metavar="@FILE", help="Use a local ticket instead of Jira")
    auth = group("auth", "Manage local browser sign-in")
    auth.add_parser("login", help="Sign in personally. Close the login tab only in shared mode.")
    auth.add_parser("status", help="Check sign-in. LOCK_PRESENT means owner unknown.").add_argument(
        "--live", action="store_true", help="Check sign-in in the configured browser"
    )
    group("browser", "Manage the shared browser").add_parser(
        "release", help="Close the project's shared browser. Save drafts and get permission first."
    )
    actions = group("finding", "Manage local findings")
    add = actions.add_parser("add", help="Record a finding or update its last sighting")
    for field in ("route", "title", "symptom"):
        add.add_argument("--" + field, required=True)
    add.add_argument("--severity", default="medium")
    add.add_argument("--ticket", dest="ticket_key")
    add.add_argument("--endpoint")
    add.add_argument("--http-status", type=int)
    add.add_argument("--screenshot", dest="screenshot_path")
    actions.add_parser("list").add_argument("--search")
    actions.add_parser("show").add_argument("id")
    if sys.argv[1:2] == ["pdf-check"] and sys.argv[2:] not in ([], ["-h"], ["--help"]):
        print("BLOCKED. Use pdf-check alone. Enter private details only at the prompts.")
        return 1
    args = parser.parse_args()
    if args.command == "map" and args.action == "unresolved":
        from dokimos.store.codemap_store import REASONS

        if not args.files and (args.details or args.reason is not None or args.after is not None):
            warnings.error("--reason, --details and --after require --files")
        if args.reason is not None and args.reason not in REASONS:
            warnings.error("Use an exact --reason label from the saved warning counts")
    if args.command == "trace":
        if (
            sum(bool(v) for v in (args.target, args.setting, args.criterion, args.cite)) != 1
            or (args.focus is not None and (not args.target or not args.focus))
            or (args.gaps is not None and args.cite)
            or (args.page is not None and (not args.cite or args.page < 1))
        ):
            parser.error("Select one trace target. Use --focus with a route or --page with --cite.")
    if args.command == "pdf-check":
        from dokimos.surface.pdf_check import pdf_check

        return pdf_check()
    if args.command == "finding" and args.action == "add":
        if args.http_status is not None and not 100 <= args.http_status <= 599:
            parser.error("--http-status must be between 100 and 599")

    try:
        if args.command == "browser":
            from dokimos.browser.shared import control

            return control("release")
        if WORK.is_symlink() or DATABASE.is_symlink() or CONFIG.is_symlink():
            parser.error("Use a local workspace without symbolic links")
        if args.command == "init":
            _init()
            return 0
        if args.command == "doctor":
            return _doctor(args.jira)
        if args.command == "mcp":
            from dokimos.surface.mcp_server import run

            return run(DATABASE)
        if not CONFIG.is_file():
            parser.error("Run /dokimos:setup or use the launcher with 'init' first.")
        if args.command == "audit":
            return _audit()
        if args.command in ("find", "trace", "knowledge", "impact") or (
            args.command == "map" and args.action == "unresolved"
        ):
            from dokimos.core.config import load_config

            cfg = load_config()
            if not cfg.repos:
                print("Configure source repositories before using the map.", file=sys.stderr)
                return 1
            if args.command == "map" and not 1 <= args.source <= len(cfg.repos):
                warnings.error(f"--source must be between 1 and {len(cfg.repos)}")
            if not DATABASE.is_file():
                print("No saved map. Run /dokimos:map first.", file=sys.stderr)
                return 1
            if args.command == "map":
                return _map(args, cfg)
            if args.command == "impact":
                from dokimos.codemap.impact import compute_impact
                from dokimos.core.sanitize import fence
                from dokimos.store.codemap_store import check_workspace
                from dokimos.surface.map_report import history_line

                with db.snapshot(DATABASE, seconds=1.0) as conn:
                    check_workspace(conn, cfg)
                    ranked = compute_impact(conn, args.target, args.top)
                    lines = [
                        f"{p['route_pattern']} (30-day file changes {p['churn_30d']}) "
                        f"{ranked.reasons[p['page_id']]}"
                        for p in ranked.pages
                    ]
                    if lines:
                        lines.insert(0, history_line(conn))
                    lines.extend(ranked.chain + ranked.rules)
                body = "\n".join(lines) or "No matches. Run /dokimos:map or use the launcher with 'map sync'."
                print(fence(body, max_lines=max(1, len(lines)), max_chars=30000, whole_lines=True))
                return 0
            if args.command == "knowledge":
                from dokimos.store.codemap_store import check_workspace
                from dokimos.store.evidence import load_entry, propose

                with db.snapshot(DATABASE) as conn:
                    generation, roots = check_workspace(conn, cfg)
                    requested = args.file.resolve(strict=True)
                    specs = [s for s in cfg.knowledge if roots[s.repo] / s.file == requested]
                    if len(specs) != 1:
                        print("Choose one configured evidence file.", file=sys.stderr)
                        return 1
                    spec = specs[0]
                    if spec.purpose in {"contract", "setting"} or spec.source_repo:
                        raise ValueError("Expected a local review proposal")
                    entry = load_entry(spec, roots[spec.repo])
                digest = propose(DATABASE, entry, generation)
                print("Unreviewed proposal. Review personally before granting this digest:", digest)
                return 0
            from dokimos.codemap.trace import Budget, explain, proof

            budget = Budget(started=start)
            with db.snapshot(DATABASE, seconds=1 if args.gaps else 0.25) as conn:
                if args.command == "find":
                    result = explain(conn, cfg, args.target, kind="phrase", cursor=args.gaps, budget=budget)
                elif args.cite:
                    result = proof(conn, cfg, args.cite, page=args.page or 1, budget=budget)
                elif args.setting or args.criterion:
                    result = explain(
                        conn,
                        cfg,
                        args.criterion or args.setting,
                        kind="criterion" if args.criterion else "setting",
                        cursor=args.gaps,
                        budget=budget,
                    )
                else:
                    result = explain(
                        conn, cfg, args.target, focus=args.focus, cursor=args.gaps, budget=budget
                    )
            print(result)
            return 0
        if args.command == "map":
            from dokimos.core.config import load_config

            return _map(args, load_config())
        if args.command == "context":
            from dokimos.core.config import load_config
            from dokimos.surface.context_packet import packet

            with closing(db.connect(DATABASE)) as conn:
                print(packet(conn, load_config(), args.target, args.paste))
            return 0
        if args.command == "auth":
            from dokimos.browser.auth import auth_command
            from dokimos.core.config import load_config

            cfg = load_config()
            live = getattr(args, "live", False)
            if cfg.browser.shared and (args.action == "login" or live):
                from dokimos.browser.shared import control

                return control(args.action, cfg, build_info())
            return auth_command(cfg, args.action, live)
        return _finding(args)
    except (OSError, sqlite3.Error, ValueError, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, SettingsError):
            print(str(exc), file=sys.stderr)
            return 1
        reading_warnings = args.command == "map" and args.action == "unresolved"
        if (reading_warnings or args.command == "impact") and getattr(
            exc, "sqlite_errorcode", None
        ) == sqlite3.SQLITE_INTERRUPT:
            task = "Warning lookup" if reading_warnings else "Impact analysis"
            print(f"{task} timed out. No results returned.", file=sys.stderr)
            return 1
        if args.command in {"find", "trace", "knowledge", "impact"} or reading_warnings:
            from dokimos.store.codemap_store import MapRefreshRequired

            if isinstance(exc, MapRefreshRequired):
                print("Map extraction changed. Run /dokimos:map (map sync) before lookup.", file=sys.stderr)
                return 1
            print(
                "Check map inputs, permissions and citations. Refresh with /dokimos:map (map sync). "
                "Use map sync --full to rebuild missing indexes.",
                file=sys.stderr,
            )
        print(
            f"Cannot complete {args.command} ({type(exc).__name__}). Check workspace data and permissions.",
            file=sys.stderr,
        )
        return 1
