"""Workspace commands. All state belongs to the current application directory."""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import time
from collections.abc import Sequence
from contextlib import closing
from functools import partial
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
    import subprocess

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
    ignored = subprocess.run(  # noqa: S603 - fixed read-only Git arguments
        [git, "check-ignore", "--quiet", ".dokimos/"], capture_output=True, timeout=2
    )
    if ignored.returncode:
        print("Warning: Git did not exclude .dokimos/. Keep it private.", file=sys.stderr)
    else:
        print("Git excludes .dokimos/")


def _init() -> None:
    _exclude_workspace()
    WORK.mkdir(mode=0o700, exist_ok=True)
    template = Path(__file__).parents[1] / "config.example.toml"
    if not CONFIG.is_file():
        with CONFIG.open("xb") as stream:
            stream.write(template.read_bytes())
    with closing(db.connect(DATABASE)):
        print("Workspace ready. Review .dokimos/config.toml before the doctor check.")


def _audit() -> int:
    try:
        files, pages, controls, hits, repairs, regressed = db.inventory(DATABASE)
    except FileNotFoundError:
        status = "missing"
    except PermissionError:
        status = "denied"
    except sqlite3.Error as exc:
        status = "busy" if db.busy(exc) else "unreadable"
    except (OSError, ValueError):
        status = "unsupported"
    else:
        print(
            f"version={__version__} status=readable files={files} pages={pages} "
            f"controls={controls} hits={hits} repairs={repairs}"
            + (f" a11y_regressed={regressed}" if regressed else "")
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
    checks["playwright"] = find_spec("playwright") is not None
    for name in ("msgspec", "blake3", "ast_grep_py"):
        try:
            import_module(name)
            checks[name] = True
        except (ImportError, OSError):
            checks[name] = False

    try:
        from dokimos.browser.auth import browser_available, offline_status, require_native
        from dokimos.core.config import load_config

        config = load_config(CONFIG)
        try:
            print("WARN  Saved Profile", offline_status(config))
        except (ValueError, PermissionError) as exc:
            checks[f"Saved Profile {exc}"] = False
        timeout = config.jira.auth_timeout_seconds
        checks[str(CONFIG)] = True
        checks["System browser"] = browser_available(config.browser.channel, config.browser.executable_path)
        if config.browser.shared:
            try:
                require_native(config)
                checks["Shared Browser configured. Later sessions can see earlier work."] = True
            except ValueError as exc:
                checks[str(exc)] = False
        else:
            checks["Per-connection browser (default)"] = True
        if approval := config.standing_approval:
            role = f" as role {approval.role}" if approval.role else ""
            kinds = ", ".join(approval.allow)
            label = f"Standing Approval for Agency {approval.agency}{role}: {kinds}"
            checks[f"{label}. A Shared Browser ignores it."] = True
        for index, repo in enumerate(config.repos, 1):
            checks[f"Source folder {index}"] = Path(repo.root).expanduser().is_dir()
    except SettingsError as exc:
        checks[str(exc)] = False
    except (OSError, ValueError, ImportError):
        checks[f"Check {CONFIG}. Run /dokimos:setup or use the launcher with 'init'."] = False
    try:
        db.check_search(DATABASE)
        checks["SQLite WAL and search"] = True
    except (sqlite3.Error, OSError):
        checks["SQLite WAL and search"] = False
    from dokimos.jira.client import auth_status

    for label, ok in checks.items():
        print("OK " if ok else "FAIL ", label)
    print(auth_status(live, timeout))
    return int(not all(checks.values()))


def _finding(args: argparse.Namespace) -> int:
    from dokimos.core.models import Finding
    from dokimos.core.sanitize import fence
    from dokimos.store import findings, navigation

    with closing(db.connect(DATABASE)) as conn:
        if args.action == "add":
            finding = Finding(**{name: getattr(args, name) for name in Finding.__struct_fields__})
            with db.write(conn):
                finding_id = findings.add_finding(conn, finding)
                row = findings.get_finding(conn, finding_id)
            print(finding_id)
            if row and row["page_id"] is None:
                print(navigation.AMBIGUOUS_PAGE, "Finding saved.", file=sys.stderr)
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
    from dokimos.surface.map_report import sync_report

    with closing(db.connect(DATABASE)) as conn:
        from dokimos.codemap.sync import sync_repos

        stats = sync_repos(conn, cfg.repos, args.full, cfg.knowledge)
        print(sync_report(conn, cfg, stats))
    return 0


def _knowledge(args: argparse.Namespace, cfg: WorkspaceConfig) -> int:
    from dokimos.store.codemap_store import propose_evidence

    with closing(db.connect(DATABASE)) as conn:
        digest = propose_evidence(conn, cfg, args.file)
    print("Unreviewed proposal. Review personally before granting this digest:", digest)
    return 0


def _parser(prog: str, *, auth_only: bool) -> tuple[argparse.ArgumentParser, argparse.ArgumentParser]:
    parser = argparse.ArgumentParser(prog=prog)
    commands = parser.add_subparsers(dest="command", required=True)

    def group(name: str, help_text: str) -> argparse._SubParsersAction[argparse.ArgumentParser]:
        return commands.add_parser(name, help=help_text).add_subparsers(dest="action", required=True)

    def auth_commands() -> None:
        auth = group("auth", "Manage local browser sign-in")
        auth.add_parser("login", help="Sign in personally. Close the login tab only in shared mode.")
        auth.add_parser("status", help="Check sign-in. LOCK_PRESENT means owner unknown.").add_argument(
            "--live", action="store_true", help="Check sign-in in the configured browser"
        )

    if auth_only:
        auth_commands()
        return parser, parser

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
            "30-day File Changes use saved Git history on unchanged syncs. Check its age and availability."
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
    trace.add_argument("--setting", help="Trace an application setting, such as a feature flag")
    trace.add_argument("--criterion")
    trace.add_argument("--cite")
    trace.add_argument("--page", type=int)
    record = group("knowledge", "Propose workspace evidence").add_parser("record")
    record.add_argument("file", type=Path)
    impact = commands.add_parser(
        "impact",
        help="Find affected pages and rules",
        description=(
            "Find affected pages and rules. Saved 30-day File Changes can affect ordering. "
            "Check the saved time and Git history availability."
        ),
    )
    impact.add_argument("target")
    impact.add_argument("--top", type=int, default=10)
    _planning_commands(commands)
    auth_commands()
    group("browser", "Manage the Shared Browser").add_parser(
        "release", help="Close the project's Shared Browser. Save drafts and get permission first."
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
    return parser, warnings


def _planning_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    ticket = commands.add_parser("ticket", help="Read a full ticket one page at a time")
    ticket.add_argument("key")
    ticket.add_argument("--page", type=int, default=1)
    context = commands.add_parser("context", help="Summarize a ticket, route, symbol or branch changes")
    given = context.add_mutually_exclusive_group(required=True)
    given.add_argument("target", nargs="?")
    given.add_argument(
        "--diff",
        metavar="BASE",
        type=_diff_base,
        help="Use files changed since a branch or commit, including uncommitted edits",
    )
    for cmd in (ticket, context):
        cmd.add_argument("--paste", metavar="@FILE", help="Use a local ticket instead of Jira")
    context.add_argument(
        "--no-sync",
        action="store_true",
        help="Read the saved map read-only without syncing sources",
    )


def _ticket(args: argparse.Namespace, cfg: WorkspaceConfig) -> int:
    from dokimos.core.sanitize import MAX_LINES, evidence_text, fence
    from dokimos.jira.client import read_ticket, ticket_key

    key = ticket_key(args.key, cfg.jira)
    if not key or args.page < 1:
        raise SettingsError("Supply a ticket key and a positive page number.")
    ticket = read_ticket(key, cfg.jira, args.paste, full=True)
    fields = (
        ("Summary", ticket.summary),
        ("Acceptance Criteria", ticket.criteria),
        ("Description", ticket.description),
        ("Comments", ticket.comments),
        ("Linked issues", ticket.links),
    )
    text = "\n".join(f"{label}\n{body}" for label, body in fields if body)
    if ticket.partial:
        text = "[Comments omitted]\n" + text
    text = "\n".join(evidence_text(text).splitlines())
    start = 0
    for page in range(1, args.page + 1):
        chunk = "".join(text[start : start + 6000].splitlines(keepends=True)[:MAX_LINES])
        start += len(chunk)
        if start == len(text) and page < args.page:
            raise SettingsError("No such ticket page. Start at --page 1.")
    print(fence(chunk))
    if start < len(text):
        print(f"Continue with the same command and --page {args.page + 1}")
    return int(ticket.failed)


def _diff_base(text: str) -> str:
    # Git receives the base as one argument; refuse option-like or unprintable values first.
    if text[:1] in ("", "-") or len(text) > 200 or not text.isprintable() or " " in text:
        raise argparse.ArgumentTypeError("expected a branch or commit as the base")
    return text


def _command_errors() -> tuple[type[Exception], ...]:
    import subprocess

    return OSError, sqlite3.Error, ValueError, subprocess.TimeoutExpired


def _handle_error(args: argparse.Namespace, exc: Exception) -> int:
    if isinstance(exc, SettingsError):
        print(str(exc), file=sys.stderr)
        return 1
    if args.command == "knowledge":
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


def _planning(args: argparse.Namespace, cfg: WorkspaceConfig) -> int:
    if args.command == "ticket":
        return _ticket(args, cfg)
    from dokimos.surface.context_packet import packet

    if args.no_sync:
        print(packet(DATABASE, cfg, args.target, args.paste, base=args.diff))
    else:
        with closing(db.connect(DATABASE)) as conn:
            print(packet(conn, cfg, args.target, args.paste, base=args.diff))
    return 0


def main(prog: str = "dokimos", argv: Sequence[str] | None = None) -> int:
    start = time.monotonic()
    os.environ.setdefault("PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD", "1")
    args_list = list(sys.argv[1:] if argv is None else argv)
    parser, warnings = _parser(prog, auth_only=args_list[:1] == ["auth"])
    if args_list[:1] == ["pdf-check"] and args_list[1:] not in ([], ["-h"], ["--help"]):
        print("BLOCKED. Use pdf-check alone. Enter private details only at the prompts.")
        return 1
    args = parser.parse_args(args_list)
    reading_warnings = args.command == "map" and args.action == "unresolved"
    if args.command == "pdf-check":
        from dokimos.surface.pdf_check import pdf_check

        return pdf_check()
    if args.command == "finding" and args.action == "add":
        if args.http_status is not None and not 100 <= args.http_status <= 599:
            parser.error("--http-status must be between 100 and 599")

    try:
        notice = partial(print, flush=True)
        if args.command == "browser":
            from dokimos.browser.shared import control as shared_control

            text, ok = shared_control("release", on_notice=notice)
            print(text)
            return int(not ok)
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
        if reading_warnings or args.command in ("find", "trace", "impact"):
            from dokimos.core.models import MapQuery
            from dokimos.surface.map_lookup import lookup

            fields = {k: v for k, v in vars(args).items() if k in MapQuery.__struct_fields__}
            answer = lookup(
                DATABASE, MapQuery("unresolved" if reading_warnings else args.command, **fields), start
            )
            if answer.outcome == "invalid":
                (warnings if reading_warnings else parser).error(answer.text)
            print(answer.text, file=sys.stdout if answer.outcome == "ok" else sys.stderr)
            return int(answer.outcome != "ok")
        if args.command == "audit":
            return _audit()
        if args.command == "finding":
            return _finding(args)
        from dokimos.core.config import load_config

        cfg = load_config()
        if args.command == "knowledge":
            if not cfg.repos:
                print("Configure source repositories before using the map.", file=sys.stderr)
                return 1
            if not DATABASE.is_file():
                print("No saved map. Run /dokimos:map first.", file=sys.stderr)
                return 1
            return _knowledge(args, cfg)
        if args.command == "map":
            return _map(args, cfg)
        if args.command in ("context", "ticket"):
            return _planning(args, cfg)
        live = getattr(args, "live", False)
        if cfg.browser.shared and (args.action == "login" or live):
            from dokimos.browser.shared import control as shared_control

            result = shared_control(args.action, cfg, build_info(), on_notice=notice)
        else:
            from dokimos.browser.auth import BrowserDriver, control

            result = control(args.action, cfg, live=live, driver=BrowserDriver(on_notice=notice))
        print(result.text)
        return int(not result.ok)
    except _command_errors() as exc:
        return _handle_error(args, exc)
