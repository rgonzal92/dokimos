"""Exercise the runner with disposable executables, never a nested pytest session."""

import fcntl
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import run_parallel as runner


def test_selection(tmp_path: Path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    for name in ("a", "b", "new"):
        (tests / f"test_{name}.py").touch()
    a, b = ("tests/test_a.py",), ("tests/test_b.py",)
    assert runner.selections(tmp_path, a, b) == (a, b, tuple(f"--ignore={p}" for p in a + b))
    (tmp_path / "outside.py").touch()
    (tests / "link.py").symlink_to(tmp_path / "outside.py")
    for bad in ((), a, b + b, ("tests/missing.py",), ("outside.py",), ("tests/link.py",)):
        with pytest.raises(ValueError):
            runner.selections(tmp_path, a, bad)
    with pytest.raises(ValueError):
        runner.selections(tmp_path, a, b + ("tests/test_new.py",))


WORKER = r"""
import os, signal, subprocess, sys, time
from pathlib import Path

folder = Path(os.environ["TMPDIR"])
name = folder.name
root = Path.cwd()
mode = os.environ["CASE"]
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
def ready(file):
    while not Path(file).exists():
        time.sleep(.01)

if name == "C":
    for other in "AB":
        assert not (Path("/proc") / Path("done-" + other).read_text()).exists()
    assert "--ignore=tests/test_browser_session.py" in sys.argv
    sys.exit(4 if mode == "usage" else 0)
ready("B" if name == "A" else "A")
if mode == "signal" and name == "B":
    os.kill(os.getpid(), signal.SIGTERM)
if mode == "exit":
    if name == "A":
        signal.pause()
    print("trace from failed worker")
    sys.exit(5)
if mode == "stall":
    signal.pause()
if name == "A" and mode in ("tree", "detached"):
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
if name == "A" and mode == "lock":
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
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import run_parallel as r
os.environ["RUNNER_PID"] = str(os.getpid())
r.ROOT = Path(sys.argv[2])
r.PYTEST = r.ROOT / "worker"
r.GRACE = (.15, .15)
r.CLEANUP_TIMEOUT = .15
if os.environ["CASE"] == "stall":
    r.TIMEOUT = .4
if os.environ["CASE"] == "startup":
    launch = subprocess.Popen
    def fail_second(*args, **kwargs):
        if Path(kwargs["env"]["TMPDIR"]).name == "B":
            raise OSError("second launch failed")
        return launch(*args, **kwargs)
    subprocess.Popen = fail_second
sys.exit(r.main())
"""


def exercise(root: Path, mode: str) -> str:
    for name in (*runner.A, *runner.B, "tests/test_new.py"):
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
        env={**os.environ, "CASE": mode},
        umask=0o002,
        capture_output=True,
        timeout=12,
        text=True,
    )
    output = result.stdout + result.stderr
    assert (result.returncode == 0) == (mode == "ok"), output
    assert "Total" in output
    if mode not in ("ok", "usage"):
        assert not (root / "C").exists() and "C not run" in output
    return output


def test_parallel_then_serial(tmp_path: Path) -> None:
    output = exercise(tmp_path, "ok")
    folders = {Path((tmp_path / name).read_text()) for name in "ABC"}
    assert len(folders) == 3
    assert all(not folder.parent.exists() for folder in folders)
    assert all(f"{name} exit 0" in output for name in "ABC")


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("exit", "trace from failed worker"),
        ("signal", "B exit -15"),
        ("usage", "C exit 4"),
        ("startup", "second launch failed"),
        ("stall", "timeout"),
    ],
)
def test_failure(tmp_path: Path, case: str, reason: str) -> None:
    output = exercise(tmp_path, case)
    assert reason in output
    assert "preserved" not in output
    if case == "exit":
        assert "A exit -2" in output and "B exit 5" in output


def test_interrupted_group(tmp_path: Path) -> None:
    try:
        output = exercise(tmp_path, "tree")
        assert "interrupt" in output and "preserved" not in output
        assert (tmp_path / "signaled").exists()
        assert not (Path("/proc") / (tmp_path / "helper").read_text()).exists()
    finally:
        (tmp_path / "release").touch()


@pytest.mark.parametrize("case", ["detached", "lock"])
def test_cleanup_blocked(tmp_path: Path, case: str) -> None:
    try:
        output = exercise(tmp_path, case)
        assert "preserved" in output
        assert not (tmp_path / "signaled").exists()
    finally:
        (tmp_path / "release").touch()
    if case == "detached":
        deadline = time.monotonic() + 3
        while not (tmp_path / "released").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (tmp_path / "released").exists()
    folder = Path((tmp_path / "A").read_text()).parent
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
