"""Exercise the runner with disposable executables, never a nested pytest session."""

import fcntl
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from itertools import cycle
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


def test_hosted_workers_cover_the_local_suite_once() -> None:
    parallel, serial = runner.batches_for(runner.ROOT, None)
    browser, mcp, remaining, extra = (
        runner.batches_for(runner.ROOT, job) for job in ("browser", "mcp", "remaining", "extra")
    )
    hosted = browser + mcp + remaining + extra
    assert sorted(item for batch in hosted for item in batch.items()) == sorted((parallel | serial).items())
    assert all(1 <= len(batch) <= 2 for batch in hosted)
    assert "A1" in browser[0] and "A3" in browser[1]
    for group in runner.BROWSER_GROUPS:
        assert parallel[group] == (*runner.BROWSER_FILES, f"--dokimos-browser-group={group}")
    assert mcp[-1] == {"M": (runner.MCP,)}
    assert remaining[-1] == serial == {"C": runner.TIMED}
    accessibility = "tests/test_accessibility.py"
    assert any((accessibility,) in batch.values() for batch in extra)
    assert f"--ignore={accessibility}" in parallel["U"]
    with pytest.raises(ValueError, match="disjoint"):
        runner.selections(runner.ROOT, {"B": (runner.BROWSER_FILES[-1],)})


def test_browser_groups_partition_whole_functions() -> None:
    import conftest

    names = [*conftest.COST, "test_new", "test_new", "test_new_again"]
    items: list[pytest.Item] = [
        Mock(spec=pytest.Function, path=runner.ROOT / path, originalname=name)
        for name, path in zip(names, cycle(runner.BROWSER_FILES), strict=False)
    ]
    config = Mock(spec=pytest.Config, invocation_params=Mock(), hook=Mock())
    config.getoption.return_value = None
    ordinary = items.copy()
    conftest.pytest_collection_modifyitems(config, ordinary)
    assert ordinary == items

    assigned = {}
    for group in runner.BROWSER_GROUPS:
        config.getoption.return_value = [group]
        config.invocation_params.args = (f"--dokimos-browser-group={group}",)
        selected = items.copy()
        conftest.pytest_collection_modifyitems(config, selected)
        assert selected
        assigned[group] = selected
    assert Counter(item for group in assigned.values() for item in group) == Counter(items)
    assert any(items[-3] in group and items[-2] in group for group in assigned.values())
    assert items[names.index("test_reset_verified_first")] in assigned["A3"]
    other = Mock(spec=pytest.Function, path=runner.ROOT / runner.MCP)
    with pytest.raises(pytest.UsageError, match="requires only"):
        conftest.pytest_collection_modifyitems(config, [*items, other])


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
    sys.exit(0)
if name == "U":
    for file in root.glob("tests/test_browser_*.py"):
        assert "--ignore=" + str(file.relative_to(root)) in sys.argv
    assert "--ignore=tests/test_auth.py" in sys.argv
for other in workers:
    ready(other)
if mode == "exit":
    if name == workers[-1]:
        results = next(s for s in sys.argv if s.startswith("--junitxml=")).partition("=")[2]
        Path(results).write_text(os.environ["RESULTS"])
        print("trace from failed worker")
        Path("failed").touch()
        sys.exit(1)
    ready("failed")
    time.sleep(.2)
if name == workers[0] and mode in ("tree", "detached"):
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
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import run_parallel as r
os.environ["RUNNER_PID"] = str(os.getpid())
r.ROOT = Path(sys.argv[2])
r.PYTEST = r.ROOT / "worker"
r.GRACE = (.15, .15)
r.CLEANUP_TIMEOUT = .15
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
    for name in (*runner.BROWSER_FILES, runner.MCP, *runner.TIMED, *extra, "tests/test_new.py"):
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


@pytest.mark.parametrize("case", ["detached", "lock"])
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
