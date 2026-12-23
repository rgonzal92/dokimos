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
# A typical new case takes 0.4s. Keep parametrizations together and charge for each one.
DEFAULT_COST = 4
COST = {
    "test_live_session": 65,
    "test_field_fast_change_and_timeout": 52,
    "test_counted_button": 50,
    "test_expiration_and_reset": 48,
    "test_act_inline_snapshot_and_live_refs": 44,
    "test_field_group_states": 43,
    "test_saved_close_cross_site_burst_and_drain_cancel": 33,
    "test_requests_outlive_batch": 26,
    "test_stale_wait_and_mount": 25,
    "test_field_401_before_and_during_observation": 24,
    "test_active_workspace": 23,
    "test_report_cannot_capture_field_state": 23,
    "test_unlisted_field_or_frame_allows_fresh_read": 23,
    "test_field_observation": 22,
    "test_pending_popup_stops_export": 22,
    "test_slow_mount_seed": 20,
    "test_cancel_during_saved_close": 19,
    "test_a_cancelled_entry_keeps_the_record_locked": 17,
    "test_reset_verified_first": 17,
    "test_popup_reset_saved_profile": 16,
    "test_pending_reset_summary": 15,
    "test_frame_diagnostics": 13,
    "test_fresh_scoped_wait_after_wrong_frame_timeout": 12,
    "test_graded_scope": 12,
    "test_saved_reset_rechecks_profile_permissions": 12,
    "test_a_person_can_click_while_an_agent_click_waits": 11,
    "test_readiness_before_dependent_action": 11,
    "test_saved_reset_keeps_session_sign_in_and_discards_drafts": 11,
    "test_saved_tab_crash_releases_profile": 11,
    "test_boundary_settle_runs_before_each_later_entry_and_captures_debounced_xhr": 10,
    "test_a_late_change_of_record_cannot_use_a_newly_enabled_field": 10,
    "test_heal_frame_and_replay": 10,
    "test_wait_for_the_agency_name_outlasts_a_temporary_no_access_label": 10,
    "test_approval_in_nested_frame": 9,
    "test_child_startup_stays_with_navigation": 9,
    "test_shared_finding": 9,
    "test_only_an_acting_step_leaves_a_field": 8,
    "test_refused_write_allows_a_corrected_request": 8,
    "test_enter_after_a_search_keeps_the_field_and_changes_it_once": 7,
    "test_a_form_waits_for_the_next_editor_before_moving_focus": 7,
    "test_a_cancelled_entry_still_needs_a_snapshot": 7,
    "test_a_row_takes_one_entry_for_each_snapshot": 6,
    "test_markup_inside_a_button_does_not_hide_its_name": 5,
    "test_a_selector_does_not_follow_a_swapped_duplicate": 3,
    "test_a_row_re_sorted_by_its_own_entry_never_sends_another_record": 3,
    "test_a_named_control_that_changes_its_record_is_not_used": 3,
    "test_every_key_that_can_change_a_value_counts_as_an_entry": 2,
    "test_a_batch_is_refused_before_the_row_is_edited": 2,
    "test_a_stale_field_is_refused_before_focus_can_lock_its_record": 2,
    "test_a_second_entry_never_reaches_a_moved_record": 2,
    "test_a_reused_editor_cannot_act_under_a_different_heading": 2,
    "test_a_field_that_changes_on_focus_receives_no_entry": 2,
    "test_a_recycled_row_is_refused_even_when_only_a_field_differs": 2,
    "test_cold_rejection_preserves_batch_without_launch": 1,
    "test_expiry_and_http_counts": 1,
    "test_generation_limit_and_filter_clipping": 1,
    "test_observation_batches": 1,
}


def _members(groups: tuple[str, ...], group: str, names: list[str]) -> set[str]:
    costs = {name: COST.get(name, DEFAULT_COST) * n for name, n in Counter(names).items()}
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
