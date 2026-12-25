"""Workspace initialization and readiness checks."""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from contextlib import closing
from fnmatch import fnmatchcase
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING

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


def _discovery(template: Path) -> None:
    from dokimos.browser.auth import browser_available
    from dokimos.core.config import load_config

    try:
        cfg = load_config(CONFIG)
        state = "fresh" if cfg == load_config(template) else "configured"
        mode = "shared" if cfg.browser.shared else "per-connection"
        jira = cfg.jira.project_key or cfg.jira.acceptance_criteria_field
        print(
            f"Workspace {state}: repos={len(cfg.repos)} browser={mode} "
            f"jira={'yes' if jira else 'no'} gitlab={'yes' if cfg.gitlab.components else 'no'} "
            f"standing_approval={'yes' if cfg.standing_approval else 'no'}"
        )
    except (ValueError, OSError):
        print("Workspace settings need review. Run doctor.")
    browsers = [name for name in ("chrome", "msedge") if browser_available(name, None)]
    tools = [name for name in ("acli", "glab") if shutil.which(name)]
    print("Installed browsers:", ", ".join(browsers) or "none")
    print("Optional tools:", ", ".join(tools) or "none")
    patterns = ("tsconfig.json", "jsconfig.json", "playwright.config.*", "*.csproj")
    found: set[str] = set()
    with os.scandir() as entries:
        for count, entry in enumerate(entries):
            if count == 10_000:
                print("Gap: Project markers may be incomplete after 10,000 entries.")
                break
            for pattern in patterns:
                if fnmatchcase(entry.name, pattern) and entry.is_file(follow_symlinks=False):
                    found.add(pattern)
            if len(found) == len(patterns):
                break
    print("Project markers:", ", ".join(p for p in patterns if p in found) or "none")


def init() -> None:
    from dokimos.browser.auth import connection_question

    _exclude_workspace()
    WORK.mkdir(mode=0o700, exist_ok=True)
    template = Path(__file__).parents[1] / "config.example.toml"
    if not CONFIG.is_file():
        with CONFIG.open("xb") as stream:
            stream.write(template.read_bytes())
    with closing(db.connect(DATABASE)):
        print("Workspace ready. Review .dokimos/config.toml before the doctor check.")
    _discovery(template)
    print(connection_question())


def _workspace_checks(config: WorkspaceConfig, checks: dict[str, bool]) -> None:
    from dokimos.browser.auth import browser_available, require_native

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
    if targets := config.gitlab.components:
        names = ", ".join(target.id for target in targets)
        checks[f"glab for read-only GitLab versions of {names}"] = shutil.which("glab") is not None
    for index, repo in enumerate(config.repos, 1):
        try:
            available = Path(repo.root).expanduser().is_dir()
        except (OSError, RuntimeError):
            available = False
        print(
            "OK " if available else "WARN ", f"Source folder {index}", "available" if available else "offline"
        )


def _installation() -> dict[str, bool]:
    from dokimos.core.accessibility import scanner

    checks = {
        "Python 3.12+": sys.version_info >= (3, 12),
        "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1": os.environ.get("PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD") == "1",
    }
    # Loading the pure Python GraphQL parser dominates startup. The install test also imports it.
    checks["graphql package"] = find_spec("graphql") is not None
    checks["playwright"] = find_spec("playwright") is not None
    try:
        checks["axe-core"] = bool(scanner())
    except (ValueError, OSError):
        checks["axe-core"] = False
    for name in ("msgspec", "blake3", "ast_grep_py"):
        try:
            import_module(name)
            checks[name] = True
        except (ImportError, OSError):
            checks[name] = False
    return checks


def doctor(live: bool = False) -> int:
    print(build_info())
    jira = None
    checks = _installation()
    try:
        from dokimos.browser.auth import offline_status
        from dokimos.core.config import load_config

        config = load_config(CONFIG, diagnose=True)
        try:
            print("WARN  Saved Profile", offline_status(config))
        except (ValueError, PermissionError) as exc:
            checks[f"Saved Profile {exc}"] = False
        jira = config.jira
        checks[str(CONFIG)] = True
        _workspace_checks(config, checks)
    except SettingsError as exc:
        checks.update(dict.fromkeys(str(exc).splitlines(), False))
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
    print(auth_status(live, jira.auth_timeout_seconds if jira else 5, jira=jira))
    return int(not all(checks.values()))
