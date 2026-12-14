"""Opt-in Linux suite.

PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 uv run --no-sync python tests/run_parallel.py
"""

import ctypes
import fcntl
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from types import FrameType

ROOT = Path(__file__).resolve().parents[1]
PYTEST = Path(sys.executable).with_name("pytest")
A = ("tests/test_browser_session.py",)
B = (
    "tests/test_mcp_server.py",
    "tests/test_release.py",
    "tests/test_setup.py",
    "tests/test_context_packet.py",
    "tests/test_core_and_budgets.py",
    "tests/test_codemap_sync.py",
)
TIMEOUT = 180.0
GRACE = (10.0, 5.0)
CLEANUP_TIMEOUT = 1.0
CHILDREN = Path("/proc/thread-self/children")
TEMP = Path("/tmp")  # noqa: S108 - checked before creating a private directory
Args = tuple[str, ...]


def selections(root: Path, a: Args = A, b: Args = B) -> tuple[Args, Args, Args]:
    files = a + b
    if not a or not b or len(set(files)) != len(files):
        raise ValueError("Expected two disjoint, nonempty file lists")
    tests = root / "tests"
    for name in files:
        path = root / name
        if (
            not path.is_file()
            or not path.is_relative_to(tests)
            or str(path.resolve().relative_to(root)) != name
        ):
            raise ValueError(f"Invalid test path {name}")
    if not any(
        str(p.relative_to(root)) not in files and p.is_file()
        for pattern in ("test_*.py", "*_test.py")
        for p in tests.rglob(pattern)
    ):
        raise ValueError("No files left for C")
    return a, b, tuple(f"--ignore={name}" for name in files)


def status(pid: int) -> os.waitid_result | None:
    # Keep the leader's PID reserved until group escalation is finished.
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)


def stop(leaders: set[int]) -> None:
    for pid in leaders:
        if status(pid) is None:
            os.kill(pid, signal.SIGINT)
    for grace, sig in zip(GRACE, (signal.SIGTERM, signal.SIGKILL), strict=True):
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            for child in map(int, CHILDREN.read_text().split()):
                with suppress(ChildProcessError, ProcessLookupError):
                    if os.getpgid(child) in leaders and status(child) is None:
                        break
            else:
                return
            time.sleep(0.03)
        for pid in leaders:
            with suppress(ProcessLookupError):
                os.killpg(pid, sig)


def check_locks(run: Path) -> None:
    def fail(exc: OSError) -> None:
        raise exc

    for path, dirs, files in run.walk(on_error=fail):
        if "SingletonLock" in files or "SingletonLock" in dirs:
            raise OSError(f"Browser lock remains under {path}")
        if path.parent.name == "profiles":
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)


def check_cleanup(run: Path) -> None:
    # Reap adopted orphans, including detached browser helpers. Never signal them.
    deadline = time.monotonic() + CLEANUP_TIMEOUT
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if time.monotonic() >= deadline:
            raise OSError("Worker descendants still running")
        if not pid:
            time.sleep(0.03)
    check_locks(run)


def main() -> int:
    start = time.monotonic()
    interrupted = False
    launched: set[str] = set()
    run = None

    def cancel(sig: int, frame: FrameType | None) -> None:
        nonlocal interrupted
        interrupted = True

    def batch(folder: Path, groups: dict[str, Args]) -> bool:
        workers: dict[str, subprocess.Popen[bytes]] = {}
        began: dict[str, float] = {}
        elapsed: dict[str, float] = {}
        passed = False

        def reap_helpers(sig: int, frame: FrameType | None) -> None:
            # MCP checks that browser PIDs disappear before pytest itself exits.
            for pid in set(map(int, CHILDREN.read_text().split())) - {p.pid for p in workers.values()}:
                with suppress(ChildProcessError):
                    os.waitpid(pid, os.WNOHANG)

        try:
            for name, args in groups.items():
                if interrupted:
                    return False
                tmp = folder / name
                tmp.mkdir(mode=0o700)
                began[name] = time.monotonic()
                workers[name] = subprocess.Popen(  # noqa: S603 - prepared environment's pytest
                    [PYTEST, "-q", "-p", "no:cacheprovider", f"--basetemp={tmp / 'p'}", *args],
                    env={**os.environ, "TMPDIR": str(tmp), "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"},
                    cwd=ROOT,
                    umask=0o077,
                    start_new_session=True,
                )
                launched.add(name)
            signal.signal(signal.SIGCHLD, reap_helpers)
            while not interrupted:
                for name in workers.keys() - elapsed.keys():
                    result = status(workers[name].pid)
                    duration = time.monotonic() - began[name]
                    if duration > TIMEOUT:
                        print(f"{name} timeout")
                        return False
                    if result is not None:
                        elapsed[name] = duration
                        if result.si_code != os.CLD_EXITED or result.si_status:
                            return False
                if len(elapsed) == len(workers):
                    passed = True
                    return True
                time.sleep(0.03)
            return False
        finally:
            if not passed and workers:
                stop({p.pid for p in workers.values()})
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            for name, worker in workers.items():
                code = worker.wait(timeout=5)
                duration = elapsed.get(name, time.monotonic() - began[name])
                print(f"{name} exit {code} in {duration:.2f}s", flush=True)

    try:
        a, b, c = selections(ROOT)
        # Linux PR_SET_CHILD_SUBREAPER makes orphaned descendants our children.
        if sys.platform != "linux" or ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:
            raise OSError("Cannot supervise Linux worker descendants")
        signal.signal(signal.SIGINT, cancel)
        signal.signal(signal.SIGTERM, cancel)
        info = TEMP.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or not info.st_mode & stat.S_ISVTX:
            raise OSError(f"Unsafe temporary root {TEMP}")
        run = Path(tempfile.mkdtemp(prefix="dokimos-", dir=TEMP))
        for groups in ({"A": a, "B": b}, {"C": c}):
            try:
                passed = batch(run, groups)
            except OSError as exc:
                print(exc, file=sys.stderr)
                passed = False
            check_cleanup(run)
            if not passed:
                break
        shutil.rmtree(run)
        run = None
        return int(not passed or interrupted)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        if interrupted:
            print("Run interrupted")
        if run is not None:
            print(f"Cleanup uncertain, preserved {run}", file=sys.stderr)
        for name in "ABC":
            if name not in launched:
                print(f"{name} not run")
        print(f"Total {time.monotonic() - start:.2f}s")


if __name__ == "__main__":
    sys.exit(main())
