"""Partition the browser module only for explicit parallel worker invocations."""

import os
import re
import signal
import sys
from collections import Counter
from pathlib import Path
from types import FrameType

import pytest

from diagnostics import record

OPTION = "--dokimos-browser-group"

# Test this checkout's code, in process and in child processes, even when the shared
# environment was installed from another worktree.
ROOT = Path(__file__).resolve().parents[1]
LIB = str(ROOT / "lib")
sys.path.insert(0, LIB)
os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, (LIB, os.environ.get("PYTHONPATH"))))


@pytest.fixture(autouse=True)
def temporary_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every test, and every child process it starts, away from real personal storage."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(OPTION, action="append", help="Internal group for tests/run_parallel.py")


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.failed:
        # Parameter IDs can contain arbitrary data. Keep only the Python function name.
        name = report.nodeid.partition("[")[0].split("::")[-1]
        test = name if re.fullmatch("test_[a-z0-9_]+", name) else "unknown"
        record(f"failed {test} {report.when}", seconds=report.duration)


# Approximate setup + call + teardown in tenths of a second from pytest --durations=0.
# A typical new case takes 0.8s. Keep parametrizations together and charge for each one.
COST = {
    "test_field_fast_change_and_timeout": 56,
    "test_counted_button": 53,
    "test_expiration_and_reset": 48,
    "test_field_group_states": 46,
    "test_live_session": 39,
    "test_stale_wait_and_mount": 33,
    "test_requests_outlive_batch": 29,
    "test_field_401_before_and_during_observation": 27,
    "test_report_cannot_capture_field_state": 26,
    "test_field_observation": 25,
    "test_pending_popup_stops_export": 25,
    "test_active_workspace": 24,
    "test_reset_verified_first": 23,
    "test_saved_close_cross_site_burst_and_drain_cancel": 23,
    "test_frame_diagnostics": 21,
    "test_cancel_during_saved_close": 19,
    "test_popup_reset_saved_profile": 17,
    "test_approval_in_nested_frame": 15,
    "test_nested_frame_requires_clear_unique_ancestors": 11,
    "test_ui_check_requires_the_whole_framed_identity": 11,
    "test_ambiguous_then_missing_label": 10,
    "test_role_is_required_even_when_source_only_knows_the_id": 10,
    "test_changed_during_action": 6,
    "test_source_without_frame_rejects_conflicting_page": 6,
    "test_error_details_keep_only_status_and_endpoint_identity": 6,
    "test_expiry_and_http_counts": 1,
}


def _members(groups: tuple[str, ...], group: str, names: list[str]) -> set[str]:
    costs = {name: COST.get(name, 8) * n for name, n in Counter(names).items()}
    if group not in groups or len(costs) < len(groups) or COST.keys() - costs.keys():
        raise pytest.UsageError("Unknown browser group, empty worker or stale test timing")
    totals = dict.fromkeys(groups, 0)
    members = set()
    # Reserve a later hosted worker before balancing the other cases.
    fixed = {"test_reset_verified_first": "A3"}
    for name in sorted(costs, key=lambda name: (name not in fixed, -costs[name], name)):
        worker = fixed.get(name) or min(groups, key=totals.__getitem__)
        if worker not in totals:
            raise pytest.UsageError(f"Missing browser group {worker} for {name}")
        totals[worker] += costs[name]
        if worker == group:
            members.add(name)
    return members


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    selected = config.getoption(OPTION)
    if selected is None:
        return
    if len(selected) != 1 or f"{OPTION}={selected[0]}" not in config.invocation_params.args:
        raise pytest.UsageError(f"Pass {OPTION} directly once, never through pytest defaults")

    from run_parallel import BROWSER, BROWSER_GROUPS, ROOT

    names = []
    for item in items:
        if not isinstance(item, pytest.Function) or item.path != ROOT / BROWSER:
            raise pytest.UsageError(f"{OPTION} requires only {BROWSER}")
        names.append(item.originalname)
    members = _members(BROWSER_GROUPS, selected[0], names)
    kept: list[pytest.Item] = []
    excluded: list[pytest.Item] = []
    for item, name in zip(items, names, strict=True):
        (kept if name in members else excluded).append(item)
    items[:] = kept
    config.hook.pytest_deselected(items=excluded)


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session: pytest.Session) -> None:
    if session.config.getoption(OPTION) is None:
        return

    # Cancelling a reset mid-launch can leave Chrome's profile lock behind.
    def stop_after_case(sig: int, frame: FrameType | None) -> None:
        session.shouldstop = "Browser worker interrupted"

    previous = signal.signal(signal.SIGINT, stop_after_case)

    def restore() -> None:
        signal.signal(signal.SIGINT, previous)

    session.config.add_cleanup(restore)
