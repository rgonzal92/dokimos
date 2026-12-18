"""Exercise scripts/mutate-changed in linked worktrees with a local uv stand-in."""

import os
import select
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

from sample_code import fixture_git

ROOT = Path(__file__).resolve().parents[1]
COMMAND = [sys.executable, "-I", "scripts/mutate-changed", "HEAD"]


@pytest.fixture
def worktrees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    main, linked = tmp_path / "main", tmp_path / "linked"
    (main / "scripts").mkdir(parents=True)
    (main / "scripts/mutate-changed").write_bytes((ROOT / "scripts/mutate-changed").read_bytes())
    (main / "pyproject.toml").write_text(
        '[tool.mutmut]\nalso_copy = ["lib"]\n'
        'pytest_add_cli_args_clean_run = ["-n",  "8"]\n'
        'pytest_add_cli_args_stats_run = ["-n", "4"]\n'
    )
    fixture_git(main, "add", ".")
    fixture_git(main, "commit", "-m", "base")
    fixture_git(main, "worktree", "add", "--detach", str(linked))
    for root in main, linked:
        (root / "lib/dokimos").mkdir(parents=True)
        (root / "lib/dokimos/__init__.py").write_text("def answer(): return 1\n")
    uv = tmp_path / "uv"
    uv.write_text(f"""#!{sys.executable}
import os, sys, tomllib
from pathlib import Path
if 'python' in sys.argv:
    print('3.12+mutmut3.10')
elif 'run' in sys.argv[sys.argv.index('mutmut')+1:]:
    workers = os.environ.get('EXPECTED_WORKERS', '4')
    assert sys.argv[sys.argv.index('--max-children')+1] == workers
    config = tomllib.loads(Path('pyproject.toml').read_text())['tool']['mutmut']
    assert config['pytest_add_cli_args_clean_run'] == ['-n', workers]
    assert config['pytest_add_cli_args_stats_run'] == ['-n', workers]
    if 'HOLD_MUTATION' in os.environ:
        Path(os.environ['HOLD_MUTATION']).write_text(str(os.getpid()))
        if int(sys.stdin.readline()):
            sys.exit(1)
    print('Mutant results\\n--------------\\n🎉 dokimos.x_answer__mutmut_1')
else:
    print('dokimos.x_answer__mutmut_1: killed')
""")
    uv.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    return main, linked


def test_worker_limit_applies_to_mutants_and_discovery_in_linked_checkout(
    worktrees: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    main, linked = worktrees
    for workers in ("4", "2"):
        if workers == "2":
            fixture_git(main, "config", "--local", "dokimos.mutationWorkers", workers)
        monkeypatch.setenv("EXPECTED_WORKERS", workers)
        subprocess.run(COMMAND, cwd=linked, check=True, timeout=10)  # noqa: S603 - local fixture
    assert (linked / "pyproject.toml").read_bytes() == (main / "pyproject.toml").read_bytes()


@pytest.mark.parametrize("value", ["0", "-1", "auto", ""])
def test_invalid_worker_limit_stops_before_starting(worktrees: tuple[Path, Path], value: str) -> None:
    main, linked = worktrees
    fixture_git(main, "config", "--local", "dokimos.mutationWorkers", value)
    result = subprocess.run(COMMAND, cwd=linked, capture_output=True, text=True, timeout=10)  # noqa: S603 - fixed script in temp repo
    assert result.returncode and "dokimos.mutationWorkers" in result.stderr
    assert not (linked / "mutants/changed").exists()


@pytest.mark.parametrize("outcome", ["success", "failure", "interrupted", "killed", "timeout"])
def test_worktrees_wait_for_running_check(worktrees: tuple[Path, Path], outcome: str) -> None:
    main, linked = worktrees
    (linked / "lib/dokimos/__init__.py").write_text("def answer(): return 2\n")
    marker = main / "worker"
    env = dict(os.environ, HOLD_MUTATION=str(marker))
    with ExitStack() as stack:
        first = subprocess.Popen(COMMAND, cwd=main, env=env, stdin=subprocess.PIPE)  # noqa: S603 - fixed script in temp repo
        stack.enter_context(first)
        stack.callback(first.kill)
        deadline = time.monotonic() + 10
        while not marker.exists():
            assert first.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)
        if outcome == "killed":
            first.kill()
            assert first.wait(timeout=10)
            again = subprocess.run(COMMAND, cwd=main, capture_output=True, timeout=10)  # noqa: S603 - fixed script in temp repo
            assert again.returncode and b"this checkout" in again.stderr

        second = subprocess.Popen(COMMAND, cwd=linked, stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # noqa: S603 - fixed script in temp repo
        stack.enter_context(second)
        stack.callback(second.kill)
        assert second.stdout and select.select([second.stdout], [], [], 10)[0]
        assert b"Waiting" in second.stdout.readline()
        assert not (linked / "mutants/changed").exists()
        if outcome == "timeout":
            second.send_signal(signal.SIGALRM)
            _, error = second.communicate(timeout=5)
            first.communicate(b"0\n", timeout=10)
            assert second.returncode and b"1 hour" in error
            return
        if outcome == "success":
            (linked / "lib/dokimos/__init__.py").write_text("")
            listing = subprocess.check_output([*COMMAND, "--list"], cwd=linked, timeout=5)  # noqa: S603 - fixture
            assert b"No changed functions" in listing
        if outcome == "interrupted":
            first.terminate()
            assert first.wait(timeout=10)
            with pytest.raises(ProcessLookupError):
                os.kill(int(marker.read_text()), 0)
        else:
            first.communicate(b"1\n" if outcome == "failure" else b"0\n", timeout=10)
            assert (first.returncode == 0) == (outcome == "success")
        assert second.wait(timeout=10) == 0
        if outcome == "success":
            assert b"No changed functions" in second.stdout.read()
