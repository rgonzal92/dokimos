"""Default pre-merge test suite on Linux.

PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 uv run --no-sync python tests/run_parallel.py
"""

import argparse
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
from collections.abc import Mapping
from contextlib import suppress
from itertools import batched
from pathlib import Path
from types import FrameType

ROOT = Path(__file__).resolve().parents[1]
PYTEST = Path(sys.executable).with_name("pytest")
Args = tuple[str, ...]
BROWSER = "tests/test_browser_session.py"
BROWSER_GROUPS = ("A1", "A2", "A3", "A4", "A5")
MCP = "tests/test_mcp_server.py"
TIMED: Args = (
    "tests/test_auth.py",
    "tests/test_guard.py",
    "tests/test_pdf_check.py",
    "tests/test_shared_browser.py",
    "tests/test_store_and_cli.py",
)
GROUPS: dict[str, Args] = {
    "B": (
        "tests/test_context_packet.py",
        "tests/test_map_lookup.py",
        "tests/test_prerequisites.py",
        "tests/test_core_and_budgets.py",
        "tests/test_setup.py",
        "tests/test_jira_criteria.py",
    ),
    "D": (
        "tests/test_general_qa.py",
        "tests/test_invoices.py",
        "tests/test_map_accuracy.py",
        "tests/test_verified.py",
        "tests/test_offline_planning.py",
        "tests/test_release.py",
    ),
    "E": (
        "tests/test_intermittent.py",
        "tests/test_knowledge.py",
        "tests/test_source_tracing.py",
        "tests/test_shared_settings.py",
    ),
    "F": (
        "tests/test_finding_status.py",
        "tests/test_codemap_sync.py",
        "tests/test_finding_history.py",
        "tests/test_preparation.py",
        "tests/test_qa.py",
        "tests/test_e2e_workflow.py",
        "tests/test_deployment.py",
    ),
}
HOSTED_ORDER = ("B", "A1", "A2", "A3", "D", "A4", "E", "A5", "F", "U")
TIMEOUT = 180.0
GRACE = (10.0, 5.0)
CLEANUP_TIMEOUT = 1.0
CHILDREN = Path("/proc/thread-self/children")
TEMP = Path("/tmp")  # noqa: S108 - checked before creating a private directory


def selections(
    root: Path, groups: Mapping[str, Args] = GROUPS, timed: Args = TIMED, *, hosted: bool = False
) -> tuple[dict[str, Args], ...]:
    if (
        not BROWSER_GROUPS
        or len(set(BROWSER_GROUPS)) != len(BROWSER_GROUPS)
        or any(not name.startswith("A") or not name[1:].isdecimal() for name in BROWSER_GROUPS)
    ):
        raise ValueError("Expected browser worker names like A1")
    if not timed:
        raise ValueError("Expected nonempty timed file list")
    if not groups or any(
        not files or not name.isalpha() or name in {"C", "M", "U"} or name.startswith("A")
        for name, files in groups.items()
    ):
        raise ValueError("Expected nonempty worker groups")
    extra = tuple(path for files in groups.values() for path in files)
    files = (BROWSER, MCP, *timed, *extra)
    if len(set(files)) != len(files):
        raise ValueError("Expected disjoint, nonempty file lists")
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
        raise ValueError("No files left for U")
    browsers = {name: (BROWSER, f"--dokimos-browser-group={name}") for name in BROWSER_GROUPS}
    unlisted = {"U": tuple(f"--ignore={name}" for name in files)}
    last = {"C": timed}
    if hosted:
        # Each CI runner warms Chrome before the timed checks in M or C.
        pool = {**browsers, **groups, **unlisted}
        ordered = [name for name in HOSTED_ORDER if name in pool]
        ordered.extend(name for name in pool if name not in ordered)
        pairs = batched(((name, pool[name]) for name in ordered), 2)
        return *(dict(pair) for pair in pairs), {"M": (MCP,)}, last
    return {**browsers, "M": (MCP,), **groups, **unlisted}, last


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
    started = time.monotonic()
    deadline = started + CLEANUP_TIMEOUT
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if time.monotonic() >= deadline:
            raise OSError("Worker descendants still running")
        if not pid:
            time.sleep(0.03)
    drained = time.monotonic()
    check_locks(run)
    print(f"Descendants {drained - started:.3f}s, lock scan {time.monotonic() - drained:.3f}s", flush=True)


def batches_for(root: Path, hosted: str | None) -> tuple[dict[str, Args], ...]:
    batches = selections(root, hosted=hosted is not None)
    # Keep A1 and A3 on one machine for reset comparisons, and warm Chrome before timed M and C.
    if hosted == "browser":
        return batches[:2]
    if hosted == "mcp":
        return (batches[2], batches[-2])
    if hosted == "remaining":
        return (batches[3], batches[-1])
    if hosted == "extra":
        return batches[4:-2]
    return batches


def main(*, hosted: str | None = None) -> int:
    start = time.monotonic()
    # Instrument only pytest. Child commands have their own startup benchmarks.
    command = [sys.executable, "-m", "coverage", "run", "-m", "pytest"] if hosted == "coverage" else [PYTEST]
    interrupted = False
    pending: dict[str, None] = {}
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
                    [*command, "-q", "-rfEs", "-p", "no:cacheprovider", f"--basetemp={tmp / 'p'}", *args],
                    env={**os.environ, "TMPDIR": str(tmp), "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"},
                    cwd=ROOT,
                    umask=0o077,
                    start_new_session=True,
                )
                del pending[name]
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
        batches = batches_for(ROOT, hosted)
        pending = dict.fromkeys(name for batch_args in batches for name in batch_args)
        # Linux PR_SET_CHILD_SUBREAPER makes orphaned descendants our children.
        if sys.platform != "linux" or ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:
            raise OSError("Cannot supervise Linux worker descendants")
        signal.signal(signal.SIGINT, cancel)
        signal.signal(signal.SIGTERM, cancel)
        info = TEMP.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or not info.st_mode & stat.S_ISVTX:
            raise OSError(f"Unsafe temporary root {TEMP}")
        run = Path(tempfile.mkdtemp(prefix="dokimos-", dir=TEMP))
        for groups in batches:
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
        for name in pending:
            print(f"{name} not run")
        print(f"Total {time.monotonic() - start:.2f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--hosted",
        nargs="?",
        const="coverage",
        choices=("browser", "mcp", "remaining", "extra", "coverage"),
        help="Run one CI group or the full hosted suite with coverage",
    )
    sys.exit(main(hosted=parser.parse_args().hosted))
