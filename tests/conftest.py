"""Partition the browser module only for explicit parallel worker invocations."""

import os
import signal
from importlib import import_module
from types import FrameType

import pytest

# Only instrument pytest workers. The CLI and hook tests measure process startup.
if os.environ.get("COVERAGE_PROCESS_START"):
    import_module("coverage").process_startup()

OPTION = "--dokimos-browser-group"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(OPTION, action="append", help="Internal group for tests/run_parallel.py")


def _members(groups: dict[str, tuple[str, ...] | None], group: str, names: set[str]) -> set[str]:
    if group not in groups or list(groups.values()).count(None) != 1:
        raise pytest.UsageError("Expected a known browser group and one remainder group")
    remaining = names.copy()
    for label, cases in groups.items():
        if cases is None:
            continue
        if not cases or len(set(cases)) != len(cases) or not remaining.issuperset(cases):
            raise pytest.UsageError(f"Empty group, missing or repeated browser test in {label}")
        remaining.difference_update(cases)
    if not remaining:
        raise pytest.UsageError("No remaining browser tests")
    return set(groups[group] or remaining)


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
    members = _members(BROWSER_GROUPS, selected[0], set(names))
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
