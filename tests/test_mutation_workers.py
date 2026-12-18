"""Exercise scripts/mutate-changed in linked worktrees with a local uv stand-in."""

import json
import os
import re
import select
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
    for script in ("mutate-changed", "check-before-review"):
        (main / "scripts" / script).write_bytes((ROOT / "scripts" / script).read_bytes())
    (main / ".gitignore").write_text("mutants/\n")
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
    if 'STATS' in os.environ:
        print('Running mutation testing', flush=True)
        print('⠋ 2/5  🎉 2 🫥 0', flush=True)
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


@pytest.mark.parametrize("outcome", ["success", "failure", "interrupted", "killed", "progress", "counts"])
def test_worktrees_wait_for_running_check(worktrees: tuple[Path, Path], outcome: str) -> None:
    main, linked = worktrees
    (linked / "lib/dokimos/__init__.py").write_text("def answer(): return 2\n")
    marker = main / "worker"
    env = dict(os.environ, HOLD_MUTATION=str(marker))
    command = COMMAND
    if outcome in {"progress", "counts"}:
        fast = (
            "import runpy; raise SystemExit(runpy.run_path('scripts/mutate-changed')['main'](['HEAD'], 0.2))"
        )
        command = [sys.executable, "-I", "-c", fast]
        if outcome == "counts":
            env["STATS"] = "yes"
    with ExitStack() as stack:
        first = subprocess.Popen(command, cwd=main, env=env, stdin=subprocess.PIPE, stderr=subprocess.PIPE)  # noqa: S603 - fixed script in temp repo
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

        second = subprocess.Popen(command, cwd=linked, stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # noqa: S603 - fixed script in temp repo
        stack.enter_context(second)
        stack.callback(second.kill)
        assert second.stdout and select.select([second.stdout], [], [], 10)[0]
        assert b"Waiting" in second.stdout.readline()
        assert not (linked / "mutants/changed").exists()
        if outcome in {"progress", "counts"}:
            for child, phase in (
                (first, b"2/5" if outcome == "counts" else b"Mutating"),
                (second, b"Waiting"),
            ):
                deadline = time.monotonic() + 5
                while True:
                    assert child.stderr and select.select([child.stderr], [], [], 3)[0]
                    progress = child.stderr.readline()
                    assert b"elapsed" in progress and child.poll() is None and time.monotonic() < deadline
                    if phase in progress:
                        break
            second.terminate()
            assert second.wait(timeout=5)
            first.terminate()
            assert first.wait(timeout=5)
            return
        if outcome == "success":
            (linked / "lib/dokimos/__init__.py").write_text("")
            listing = subprocess.check_output([*COMMAND, "--list"], cwd=linked, timeout=5)  # noqa: S603 - fixture
            assert b"No changed functions" in listing
        if outcome == "interrupted":
            first.terminate()
            assert first.wait(timeout=10)
            verified = subprocess.run([*COMMAND, "--check"], cwd=main, timeout=5)  # noqa: S603 - fixture
            assert verified.returncode
            with pytest.raises(ProcessLookupError):
                os.kill(int(marker.read_text()), 0)
        else:
            first.communicate(b"1\n" if outcome == "failure" else b"0\n", timeout=10)
            assert (first.returncode == 0) == (outcome == "success")
        assert second.wait(timeout=10) == 0
        if outcome == "success":
            assert b"No changed functions" in second.stdout.read()


@pytest.mark.parametrize("config", [".codex/hooks.json", ".claude/settings.json"])
def test_review_requires_report_for_the_pr_in_the_command_worktree(
    worktrees: tuple[Path, Path], config: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, linked = worktrees
    groups = json.loads((ROOT / config).read_text())["hooks"]["PreToolUse"]
    tool = "exec_command" if config == ".codex/hooks.json" else "Bash"
    (guard,) = [h["command"] for g in groups if re.fullmatch(g["matcher"], tool) for h in g["hooks"]]
    assert any(re.fullmatch(g["matcher"], "Bash") and g["hooks"][0]["command"] == guard for g in groups)
    assert "scripts/check-before-review" in guard
    base = fixture_git(main, "rev-parse", "HEAD")
    fixture_git(main, "update-ref", "refs/remotes/origin/main", base)
    fixture_git(main, "remote", "add", "origin", str(main))
    fixture_git(linked, "switch", "-c", "fix/answer")
    fixture_git(linked, "add", "lib")
    fixture_git(linked, "commit", "-m", "change answer")
    head = fixture_git(linked, "rev-parse", "HEAD")
    gh = main.parent / "gh"
    gh.write_text(f"""#!{sys.executable}
import json, os, sys
if sys.argv[1:3] == ['repo', 'view']:
    print(json.dumps(dict(nameWithOwner='demo/example', url='https://example.test/demo/example',
                          defaultBranchRef=dict(name='main'))))
else:
    assert sys.argv[1:3] == ['pr', 'view']
    assert sys.argv[3] in ('42', 'https://example.test/demo/example/pull/42')
    print(json.dumps(dict(baseRefName='main', baseRefOid=os.getenv('BASE', '{base}'),
                          headRefName='fix/answer', headRefOid=os.getenv('HEAD_SHA', '{head}'),
                          isCrossRepository=False)))
""")
    gh.chmod(0o700)

    def review(command: str, *, cwd: Path = linked) -> subprocess.CompletedProcess[str]:
        args = dict(cmd=command, workdir=str(cwd)) if tool == "exec_command" else dict(command=command)
        event = dict(tool_name=tool, cwd=str(cwd), tool_input=args)
        return subprocess.run(  # noqa: S603 - local hook with a synthetic GitHub CLI
            ["/bin/sh", "-c", guard],
            env=dict(os.environ, CLAUDE_PROJECT_DIR=str(main)),
            input=json.dumps(event),
            cwd=main,
            capture_output=True,
            text=True,
            timeout=10,
        )

    foreign = main.parent / "other"
    fixture_git(foreign, "status")
    assert "worktree of this repository" in review("gh pr ready 42", cwd=foreign).stderr
    for command in (
        "gh pr create -d",
        "gh pr create -fd",
        "gh pr create --dry-run --fill",
        "gh pr create --draft",
        "gh pr view 42 # don't merge",
        "echo 'gh pr merge 42'",
    ):
        assert review(command).returncode == 0
    guarded = (
        "gh pr ready 42",
        "if true; then gh pr ready 42; fi",
        "gh pr create --fill # --draft",
        "gh pr ready 42 # --undo",
        "echo start # comment\ngh pr ready 42",
        "gh pr create --draft --draft=false",
        "gh pr merge --rebase 42",
        "gh pr ready https://example.test/demo/example/pull/42",
        "gh pr create --base main -H fix/answer",
        "true && gh pr create --draft=false --title 'quoted --draft'",
    )
    for command in guarded:
        blocked = review(command)
        assert blocked.returncode == 2 and "scripts/mutate-changed origin/main" in blocked.stderr
    subprocess.run([*COMMAND[:-1], "origin/main"], cwd=linked, check=True, timeout=10)  # noqa: S603 - fixture
    for command in guarded:
        allowed = review(command)
        assert allowed.returncode == 0, allowed.stderr
    assert review(f"cd {linked} && gh pr ready 42", cwd=main).returncode == 0
    assert review("GH_REPO=other/project gh pr ready 42").returncode == 2
    assert review("gh pr create --head main").returncode == 2
    assert review("gh pr create --base missing").returncode == 2
    monkeypatch.setenv("BASE", head)
    assert review("gh pr ready 42").returncode == 2
    monkeypatch.delenv("BASE")
    monkeypatch.setenv("HEAD_SHA", base)
    assert review("gh pr merge 42").returncode == 2
    monkeypatch.delenv("HEAD_SHA")
    (linked / "lib/dokimos/__init__.py").write_text("")
    assert review("gh pr ready 42").returncode == 2
