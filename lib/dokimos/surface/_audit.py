"""Present a redacted snapshot of local Dokimos workspace activity."""

import argparse
import sqlite3
from collections import Counter
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import msgspec

from dokimos import __version__
from dokimos.core import SettingsError
from dokimos.core.config import load_config
from dokimos.core.files import read_allowlist
from dokimos.core.plan import PlanAudit, summarize_ledgers
from dokimos.core.report import DEFAULT_ENV, ReportEnv, RunAudit, newest_run, summarize_run
from dokimos.store import db
from dokimos.store.audit import DatabaseAudit, read_database
from dokimos.surface import build_info
from dokimos.surface._plan_files import MissingPlanFolder, RecoveryNeeded, plan_folder


class ConfigAudit(msgspec.Struct, frozen=True):
    status: str
    browser: dict[str, bool | int] = {}
    repos: int = 0
    repo_roles: dict[str, int] = {}
    standing_approval: bool = False
    gitlab_components: int = 0
    jira_project_key: bool = False
    jira_acceptance_criteria_field: bool = False
    counted_controls: int = 0
    field_state: bool = False


class GrantAudit(msgspec.Struct, frozen=True):
    status: str
    entries: int = 0


class AuditSnapshot(msgspec.Struct, frozen=True):
    version: str
    build: str
    installed: bool
    database: DatabaseAudit
    plans: PlanAudit
    usage: dict[str, object] | str
    latest_run: RunAudit
    workspace: ConfigAudit
    grants: dict[str, GrantAudit]


def _plain(database: Path) -> int:
    try:
        files, pages, controls, hits, repairs, regressed = db.inventory(database)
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


def _workspace(path: Path) -> ConfigAudit:
    try:
        cfg = load_config(path, safe=True)
    except FileNotFoundError:
        return ConfigAudit("missing")
    except (OSError, ValueError):
        return ConfigAudit("unsafe")
    browser = {
        "shared": cfg.browser.shared,
        "headless": cfg.browser.headless,
        "settle_timeout_seconds": cfg.browser.settle_timeout_seconds,
        "wait_timeout_seconds": cfg.browser.wait_timeout_seconds,
        "keep_raw_console": cfg.browser.keep_raw_console,
    }
    return ConfigAudit(
        "readable",
        browser,
        len(cfg.repos),
        dict(Counter(repo.role for repo in cfg.repos)),
        cfg.standing_approval is not None,
        len(cfg.gitlab.components),
        bool(cfg.jira.project_key),
        bool(cfg.jira.acceptance_criteria_field),
        len(cfg.counted_controls),
        cfg.field_state is not None,
    )


def _grant(name: str) -> GrantAudit:
    try:
        return GrantAudit("readable", len(read_allowlist(name)))
    except FileNotFoundError:
        return GrantAudit("missing")
    except OSError:
        return GrantAudit("unsafe")
    except ValueError:
        return GrantAudit("invalid")


def _plans() -> PlanAudit:
    try:
        with plan_folder() as folder:
            if folder.notice:
                return PlanAudit(partial=True, recovery_needed=True)
            ledgers, unreadable, partial = folder.ledgers()
        return summarize_ledgers(ledgers, unreadable=unreadable, partial=partial)
    except RecoveryNeeded:
        return PlanAudit(partial=True, recovery_needed=True)
    except MissingPlanFolder:
        return PlanAudit()
    except SettingsError:
        return PlanAudit(partial=True)


def _build(plugin_root: Path | None) -> tuple[str, str, bool]:
    try:
        installed = version("dokimos") == __version__
    except PackageNotFoundError:
        installed = False
    try:
        build = build_info(plugin_root).split()[2].removeprefix("build=")
    except OSError:
        build = "unavailable"
    return __version__, build, installed


def collect_detail(
    database: Path, run: str | None = None, *, env: ReportEnv = DEFAULT_ENV, plugin_root: Path | None = None
) -> AuditSnapshot:
    from dokimos.store.usage import read_usage

    try:
        chosen = newest_run(env) if run is None else run
        report = summarize_run(chosen, env=env) if chosen is not None else RunAudit("none")
    except FileNotFoundError:
        chosen, report = None, RunAudit("none")
    except OverflowError:
        chosen, report = None, RunAudit("partial")
    except OSError:
        chosen, report = None, RunAudit("unsafe")
    return AuditSnapshot(
        *_build(plugin_root),
        read_database(database),
        _plans(),
        read_usage(database.with_name("usage.json"), chosen) or "unrecorded",
        report,
        _workspace(database.with_name("config.toml")),
        {name: _grant(name) for name in ("jira.allow", "console.allow")},
    )


def render_detail(snapshot: AuditSnapshot) -> str:
    data = msgspec.to_builtins(snapshot)
    db_info, plans, report, cfg = snapshot.database, snapshot.plans, snapshot.latest_run, snapshot.workspace
    data["database"]["schema_placeholders"] = db_info.schema_placeholders
    data["plans"].update(
        finalized=plans.finalized,
        linked_runs=plans.linked_runs,
        multi_run=plans.multi_run,
        recovery_needed=plans.recovery_needed,
    )
    data["latest_run"].update(
        assessments=report.assessments,
        diagnostics_dropped=report.diagnostics_dropped,
        steps_sent=report.steps_sent,
    )
    if not report.checks:
        del data["latest_run"]["checks"]
    data["workspace"].update(
        repo_roles=cfg.repo_roles,
        gitlab_components=cfg.gitlab_components,
        jira_project_key=cfg.jira_project_key,
        jira_acceptance_criteria_field=cfg.jira_acceptance_criteria_field,
    )
    return msgspec.json.encode(data).decode()


def run(
    args: argparse.Namespace, database: Path, *, env: ReportEnv = DEFAULT_ENV, plugin_root: Path | None = None
) -> int:
    if not args.detail:
        if args.run is not None:
            print("Use --run with audit --detail.")
            return 1
        return _plain(database)
    detail = collect_detail(database, args.run, env=env, plugin_root=plugin_root)
    print(render_detail(detail))
    return int(detail.latest_run.status == "invalid")
