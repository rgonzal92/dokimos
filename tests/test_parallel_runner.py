"""Exercise the runner with disposable executables, never a nested pytest session."""

import fcntl
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

import run_parallel as runner


def test_failed_measurement_omits_paths_and_parameters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import conftest

    path = tmp_path / "metrics"
    monkeypatch.setenv("DOKIMOS_TEST_METRICS", str(path))
    report = Mock(failed=False, nodeid="/private/test.py::test_example[private::test_other]", when="call")
    report.duration = 0.137
    conftest.pytest_runtest_logreport(report)
    assert not path.exists()
    report.failed = True
    conftest.pytest_runtest_logreport(report)
    assert path.read_text() == "failed test_example call seconds=0.137\n"


def test_offline_profile_timings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from diagnostics import check_offline_status

    path = tmp_path / "metrics"
    monkeypatch.setenv("DOKIMOS_TEST_METRICS", str(path))
    clock = iter([1.0, 1.023, 2.0, 2.137]).__next__
    run = Mock(return_value=subprocess.CompletedProcess(["dokimos"], 1, "BUSY. Private /path", ""))
    check_offline_status("default", "BUSY. Private", clock, run)
    with pytest.raises(AssertionError, match="137.0 ms"):
        check_offline_status("shared", "BUSY", clock, run)
    assert path.read_text() == "offline default BUSY seconds=0.023\noffline shared BUSY seconds=0.137\n"


def test_timing_summary(tmp_path: Path) -> None:
    path = tmp_path / "metrics"
    path.write_text(
        "guard seconds=0.015\n"
        "offline default MISSING seconds=0.023\n"
        "offline shared UNCHECKED seconds=0.036\n"
        "offline default LOCK_PRESENT seconds=0.137\n"
        "offline shared BUSY seconds=0.098\n"
        "offline shared /private seconds=1\n"
        "guard seconds=0.025\n"
    )
    awk = shutil.which("awk")
    assert awk
    summary = subprocess.run(  # noqa: S603 - same awk script as CI
        [awk, "-f", runner.ROOT / "tests/summarize.awk", path], capture_output=True, text=True, check=True
    )
    assert summary.stdout.splitlines() == [
        "- Saved Profile (default) MISSING — 23.0 ms",
        "- Saved Profile (shared) UNCHECKED — 36.0 ms",
        "- Saved Profile (default) LOCK_PRESENT — 137.0 ms",
        "- Saved Profile (shared) BUSY — 98.0 ms",
        "- guard — 2 calls, 20.0 ms average, 25.0 ms maximum",
    ]


def test_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    extra = tuple(path for files in runner.GROUPS.values() for path in files)
    for name in (runner.BROWSER, runner.MCP, *runner.TIMED, *extra, "tests/test_new.py"):
        (tmp_path / name).touch()
    parallel, serial = runner.selections(tmp_path)
    files = (runner.BROWSER, runner.MCP, *runner.TIMED, *extra)
    assert parallel == {
        **{name: (runner.BROWSER, f"--dokimos-browser-group={name}") for name in runner.BROWSER_GROUPS},
        "M": (runner.MCP,),
        **runner.GROUPS,
        "U": tuple(f"--ignore={p}" for p in files),
    }
    assert serial == {"C": runner.TIMED}
    hosted = runner.selections(tmp_path, hosted=True)
    assert runner.batches_for(tmp_path, None) == (parallel, serial)
    browser = runner.batches_for(tmp_path, "browser")
    mcp = runner.batches_for(tmp_path, "mcp")
    remaining = runner.batches_for(tmp_path, "remaining")
    extra_group = runner.batches_for(tmp_path, "extra")
    assert set(browser[0]) == {"B", "A1"} and set(browser[1]) == {"A2", "A3"}
    assert set(mcp[0]) == {"D", "A4"} and mcp[-1] == {"M": (runner.MCP,)}
    assert set(remaining[0]) == {"E", "A5"} and remaining[-1] == serial
    assert len(extra_group) == 1 and set(extra_group[0]) == {"F", "U"}
    assert sorted(
        item for batch in browser + mcp + remaining + extra_group for item in batch.items()
    ) == sorted(item for batch in hosted for item in batch.items())
    assert "B" in hosted[0] and len(hosted[0]) == 2
    assert hosted[-2:] == ({"M": (runner.MCP,)}, serial)
    assert all(1 <= len(batch) <= 2 for batch in hosted)
    assert sorted(item for batch in hosted for item in batch.items()) == sorted((parallel | serial).items())
    (tmp_path / "outside.py").touch()
    (tests / "link.py").symlink_to(tmp_path / "outside.py")
    no_groups, overlap, bad_path = (
        "Expected nonempty worker groups",
        "Expected disjoint, nonempty file lists",
        "Invalid test path",
    )
    bad_groups: tuple[tuple[dict[str, tuple[str, ...]], str], ...] = (
        ({}, no_groups),
        ({"B": ()}, no_groups),
        ({"C": runner.GROUPS["B"]}, no_groups),
        ({"M": runner.GROUPS["B"]}, no_groups),
        ({"U": runner.GROUPS["B"]}, no_groups),
        ({"A9": runner.GROUPS["B"]}, no_groups),
        ({"B": (runner.BROWSER,)}, overlap),
        ({"B": (runner.MCP,)}, overlap),
        ({"B": (runner.TIMED[0],)}, overlap),
        ({"B": runner.GROUPS["B"] * 2}, overlap),
        ({"B": runner.GROUPS["B"], "D": (runner.GROUPS["B"][0],)}, overlap),
        ({"B": ("tests/missing.py",)}, bad_path),
        ({"B": ("outside.py",)}, bad_path),
        ({"B": ("tests/link.py",)}, bad_path),
    )
    for bad, message in bad_groups:
        with pytest.raises(ValueError, match=message):
            runner.selections(tmp_path, bad)
    with pytest.raises(ValueError, match="Expected nonempty timed file list"):
        runner.selections(tmp_path, timed=())
    with pytest.raises(ValueError, match="No files left for U"):
        runner.selections(tmp_path, {**runner.GROUPS, "Z": ("tests/test_new.py",)})
    for invalid in ((), ("B",), ("../outside",), ("A1", "A1")):
        monkeypatch.setattr(runner, "BROWSER_GROUPS", invalid)
        with pytest.raises(ValueError, match="Expected browser worker names like A1"):
            runner.selections(tmp_path)


def test_ordinary_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    import conftest

    config = Mock(spec=pytest.Config, invocation_params=Mock())
    config.getoption.return_value = None
    monkeypatch.setitem(sys.modules, "run_parallel", None)
    original = Mock(spec=pytest.Item)
    items: list[pytest.Item] = [original]
    conftest.pytest_collection_modifyitems(config, items)
    assert items == [original]
    config.getoption.return_value = ["A1"]
    config.invocation_params.args = ("-q",)
    with pytest.raises(pytest.UsageError):
        conftest.pytest_collection_modifyitems(config, items)
    assert items == [original]


def test_exact_browser_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    import conftest

    config = Mock(spec=pytest.Config, invocation_params=Mock(), hook=Mock())

    def case(name: str) -> Mock:
        item = Mock(spec=pytest.Function, path=runner.ROOT / runner.BROWSER, originalname=name)
        item.keywords = {"test_login": True}
        return item

    first, second = case("test_login"), case("test_login")
    first.name, second.name = "test_login[0]", "test_login[1]"
    prefix, new = case("test_login_again"), case("test_new")
    new.name = "test_new[test_login]"
    original: list[pytest.Item] = [prefix, first, new, second]

    def select(group: str) -> list[pytest.Item]:
        config.getoption.return_value = [group]
        config.invocation_params.args = (f"--dokimos-browser-group={group}",)
        items = original.copy()
        conftest.pytest_collection_modifyitems(config, items)
        return items

    monkeypatch.setattr(runner, "BROWSER_GROUPS", ("A1", "A2"))
    monkeypatch.setattr(conftest, "COST", {"test_login": 9})
    assert select("A1") == [first, second]
    config.hook.pytest_deselected.assert_called_once_with(items=[prefix, new])
    assert select("A2") == [prefix, new]
    with pytest.raises(pytest.UsageError):
        select("unknown")
    with pytest.raises(pytest.UsageError, match="empty worker"):
        conftest._members(runner.BROWSER_GROUPS, "A1", ["test_login"])
    with monkeypatch.context() as patch:
        patch.setitem(conftest.COST, "test_renamed", 9)
        with pytest.raises(pytest.UsageError, match="stale test timing"):
            select("A1")
    first.path = runner.ROOT / runner.MCP
    with pytest.raises(pytest.UsageError):
        select("A1")


def test_balance_new_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    import conftest

    groups = ("A1", "A2", "A3")
    monkeypatch.setattr(conftest, "COST", {"slow": conftest.DEFAULT_COST * 5})
    names = ["slow", *(f"new_{i}" for i in range(16))]
    assigned = [conftest._members(groups, group, names) for group in groups]
    assert sorted(name for cases in assigned for name in cases) == sorted(names)
    expected = conftest.DEFAULT_COST * 7
    assert [sum(conftest.COST.get(name, conftest.DEFAULT_COST) for name in cases) for cases in assigned] == [
        expected
    ] * 3
    assert assigned == [conftest._members(groups, group, names[::-1]) for group in groups]


def test_later_reset_stays_in_a_later_hosted_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    import conftest

    later = "test_reset_verified_first"
    costs = {later: 15, "long": 60, "medium": 30, "short": 15, "tiny": 5}
    monkeypatch.setattr(conftest, "COST", costs)
    groups = runner.BROWSER_GROUPS
    cases = [later, later, "long", "medium", "short", "tiny"]
    assigned = {group: conftest._members(groups, group, cases) for group in groups}
    hosted = runner.selections(runner.ROOT, hosted=True)
    assert any(assigned[group] == {later} for batch in hosted[1:-2] for group in batch)
    assert sorted(case for names in assigned.values() for case in names) == sorted(costs)
    with pytest.raises(pytest.UsageError, match="Missing browser group"):
        conftest._members(("A1", "A2"), "A1", cases)


def test_browser_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    import conftest

    session = Mock(spec=pytest.Session, config=Mock(), shouldstop=False)
    install = Mock(return_value=signal.default_int_handler)
    monkeypatch.setattr(signal, "signal", install)
    session.config.getoption.return_value = None
    conftest.pytest_runtestloop(session)
    install.assert_not_called()
    session.config.getoption.return_value = ["A1"]
    conftest.pytest_runtestloop(session)
    sig, handler = install.call_args.args
    assert sig == signal.SIGINT and not session.shouldstop
    handler(sig, None)
    assert session.shouldstop
    session.config.add_cleanup.call_args.args[0]()
    install.assert_called_with(signal.SIGINT, signal.default_int_handler)


PARALLEL = (*runner.BROWSER_GROUPS, "M", *runner.GROUPS, "U")
LAST = PARALLEL[-1]

WORKER = r"""
import os, signal, subprocess, sys, time
from pathlib import Path

folder = Path(os.environ["TMPDIR"])
name = folder.name
root = Path.cwd()
mode = os.environ["CASE"]
workers = os.environ["WORKERS"].split()
args = [s for s in sys.argv if s.startswith("--dokimos-browser-group=")]
assert args == ([f"--dokimos-browser-group={name}"] if name.startswith("A") else [])
assert os.getpid() == os.getpgrp()
assert folder.stat().st_mode & 0o777 == 0o700
assert folder.parent.stat().st_mode & 0o777 == 0o700
home = folder / "home"
home.mkdir()
assert home.stat().st_mode & 0o777 == 0o700
assert "--basetemp=" + str(folder / "p") in sys.argv
assert "no:cacheprovider" in sys.argv
assert root == Path(sys.argv[0]).parent
(root / name).write_text(str(folder))
Path("pid-" + name).write_text(str(os.getpid()))
def ready(file):
    deadline = time.monotonic() + 4
    while not Path(file).exists():
        assert time.monotonic() < deadline
        time.sleep(.01)

if name == "C":
    for file in root.glob("pid-*"):
        assert file.name == "pid-C" or not (Path("/proc") / file.read_text()).exists()
    assert "tests/test_auth.py" in sys.argv
    sys.exit(4 if mode == "usage" else 0)
if name == "U":
    assert "--ignore=tests/test_browser_session.py" in sys.argv
    assert "--ignore=tests/test_auth.py" in sys.argv
for other in workers:
    if mode != "startup":
        ready(other)
if mode == "signal" and name == workers[-1]:
    os.kill(os.getpid(), signal.SIGTERM)
if mode == "exit":
    if name == workers[-1]:
        results = next(s for s in sys.argv if s.startswith("--junitxml=")).partition("=")[2]
        Path(results).write_text(os.environ["RESULTS"])
        print("trace from failed worker")
        Path("failed").touch()
        sys.exit(1)
    ready("failed")
    time.sleep(.2)
if mode == "stall" and name == workers[0]:
    signal.pause()
if name == workers[0] and mode in ("tree", "detached", "child"):
    child = subprocess.Popen(
        [sys.executable, "-c", Path("helper.py").read_text()],
        start_new_session=mode == "detached", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    ready("helper")
    if mode == "tree":
        parent = int(os.environ["RUNNER_PID"])
        assert os.getppid() == parent
        os.kill(parent, signal.SIGINT)
        signal.pause()
if name == workers[0] and mode == "lock":
    (folder / "SingletonLock").touch()
Path("done-" + name).write_text(str(os.getpid()))
"""

HELPER = r"""
import signal, os, time
from pathlib import Path
def record(*args):
    Path("signaled").touch()
for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, record)
marker = Path(os.environ["TMPDIR"]) / "active"
marker.touch()
Path("helper").write_text(str(os.getpid()))
deadline = time.monotonic() + 15
while not Path("release").exists():
    assert time.monotonic() < deadline
    time.sleep(.01)
marker.unlink()
Path("released").touch()
"""

# Override only the executable, checkout and test deadlines in a fresh runner process.
DRIVER = """
import os, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import run_parallel as r
os.environ["RUNNER_PID"] = str(os.getpid())
r.ROOT = Path(sys.argv[2])
r.PYTEST = r.ROOT / "worker"
r.GRACE = (.15, .15)
r.CLEANUP_TIMEOUT = .15
if os.environ["CASE"] == "stall":
    r.TIMEOUT = 3
if os.environ["CASE"] == "startup":
    second = os.environ["WORKERS"].split()[1]
    launch = subprocess.Popen
    def fail_launch(*args, **kwargs):
        if Path(kwargs["env"]["TMPDIR"]).name == second:
            raise OSError("second launch failed")
        return launch(*args, **kwargs)
    subprocess.Popen = fail_launch
sys.exit(r.main())
"""


RESULTS = """<testsuites><testsuite>
<testcase classname="tests.test_new" name="test_ok" file="tests/test_new.py"/>
<testcase classname="tests.test_new" name="test_later" file="tests/test_new.py"><skipped/></testcase>
<testcase classname="tests.test_new" name="test_sum[1]" file="tests/test_new.py"><failure/></testcase>
<testcase classname="tests.test_new" name="test_setup" file="tests/test_new.py"><error/></testcase>
<testcase classname="" name="tests.test_broken"><error/></testcase>
</testsuite></testsuites>"""


def exercise(root: Path, mode: str) -> str:
    extra = tuple(path for files in runner.GROUPS.values() for path in files)
    for name in (runner.BROWSER, runner.MCP, *runner.TIMED, *extra, "tests/test_new.py"):
        file = root / name
        file.parent.mkdir(exist_ok=True)
        file.touch()
    (root / "helper.py").write_text(HELPER)
    exe = root / "worker"
    exe.write_text(f"#!{sys.executable}\n{WORKER}")
    exe.chmod(0o700)
    result = subprocess.run(  # noqa: S603 - local stand-ins in a private directory
        [sys.executable, "-c", DRIVER, Path(runner.__file__).parent, root],
        cwd=root.parent,
        env={**os.environ, "CASE": mode, "WORKERS": " ".join(PARALLEL), "RESULTS": RESULTS},
        umask=0o002,
        capture_output=True,
        timeout=12,
        text=True,
    )
    output = result.stdout + result.stderr
    assert (result.returncode == 0) == (mode == "ok"), output
    assert "Total" in output
    assert (root / "C").exists() == (mode != "tree"), output
    return output


def summary(output: str) -> list[str]:
    return output[output.index("\nSummary\n") + 1 :].splitlines()[1:]


def test_parallel_then_serial(tmp_path: Path) -> None:
    output = exercise(tmp_path, "ok")
    names = (*PARALLEL, "C")
    folders = {Path((tmp_path / name).read_text()) for name in names}
    assert len(folders) == len(names)
    assert all(not folder.parent.exists() for folder in folders)
    assert all(f"{name} exit 0 in " in output for name in names)
    assert output.count("Descendants") == output.count("lock scan") == 2
    assert summary(output) == [f"Passed {', '.join(names)}", "Tests 0 passed, 0 failed, 0 skipped"]


@pytest.mark.parametrize(
    ("case", "failed", "reason", "trace"),
    [
        ("signal", LAST, "exit -15", ""),
        ("usage", "C", "exit 4", ""),
        ("startup", PARALLEL[1], "could not start", "second launch failed"),
        ("stall", PARALLEL[0], "timeout", ""),
    ],
)
def test_a_failed_group_never_stops_the_others(
    tmp_path: Path, case: str, failed: str, reason: str, trace: str
) -> None:
    output = exercise(tmp_path, case)
    passed = [name for name in (*PARALLEL, "C") if name != failed]
    assert trace in output and "preserved" not in output
    assert all(f"{name} exit 0 in " in output for name in passed)
    assert summary(output)[:2] == [f"Passed {', '.join(passed)}", f"Failed {failed} ({reason})"]


def test_the_summary_names_every_failed_test(tmp_path: Path) -> None:
    output = exercise(tmp_path, "exit")
    assert "trace from failed worker" in output
    assert summary(output) == [
        f"Passed {', '.join((*PARALLEL[:-1], 'C'))}",
        f"Failed {LAST} (exit 1)",
        "Tests 1 passed, 3 failed, 1 skipped",
        "FAILED tests/test_new.py::test_sum[1]",
        "FAILED tests/test_new.py::test_setup",
        "FAILED tests.test_broken",
    ]


def test_interrupted_group(tmp_path: Path) -> None:
    try:
        output = exercise(tmp_path, "tree")
        assert "Run interrupted" in output and "preserved" not in output
        assert "Not run C" in summary(output)
        assert (tmp_path / "signaled").exists()
        assert not (Path("/proc") / (tmp_path / "helper").read_text()).exists()
    finally:
        (tmp_path / "release").touch()


@pytest.mark.parametrize("case", ["detached", "child", "lock"])
def test_cleanup_blocked(tmp_path: Path, case: str) -> None:
    try:
        output = exercise(tmp_path, case)
        assert "preserved" in output
        assert summary(output)[0] == f"Passed {', '.join((*PARALLEL, 'C'))}"
        assert summary(output)[1].startswith("Cleanup failed. ")
        assert not (tmp_path / "signaled").exists()
    finally:
        (tmp_path / "release").touch()
    if case != "lock":
        deadline = time.monotonic() + 3
        while not (tmp_path / "released").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (tmp_path / "released").exists()
    folder = Path((tmp_path / PARALLEL[0]).read_text()).parent
    assert folder.parent == Path("/tmp")  # noqa: S108 - confirm the runner's private directory
    assert folder.is_dir() and folder.name.startswith("dokimos-")
    assert not folder.is_symlink() and folder.stat().st_uid == os.getuid()
    assert str(folder) in output
    shutil.rmtree(folder)


def test_profile_lock(tmp_path: Path) -> None:
    profile = tmp_path / "profiles" / "example"
    profile.mkdir(parents=True)
    fd = os.open(profile, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            runner.check_locks(tmp_path)
        elsewhere = tmp_path / "outside"
        elsewhere.mkdir()
        (elsewhere / "profiles").symlink_to(profile.parent)
        runner.check_locks(elsewhere)
    finally:
        os.close(fd)
