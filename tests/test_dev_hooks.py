"""The Claude Code hooks in `.claude/settings.json`, mirrored for Codex in `.codex/hooks.json`."""

import json
import re
import subprocess
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUDGETS = ROOT / "tests" / "test_core_and_budgets.py"


def hook(script: str, event: Mapping[str, object]) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-I", str(ROOT / "scripts" / script)]
    return subprocess.run(  # noqa: S603 - this repo's own hook scripts
        command, input=json.dumps(event), capture_output=True, text=True, timeout=60
    )


def patch_limit_edit(change: int) -> dict[str, object]:
    found = re.search(r"^PATCH_LIMIT = (\d+)", BUDGETS.read_text(), re.MULTILINE)
    assert found
    current = int(found[1])
    edit = {
        "file_path": str(BUDGETS),
        "old_string": f"PATCH_LIMIT = {current}",
        "new_string": f"PATCH_LIMIT = {current + change}",
    }
    return {"tool_name": "Edit", "tool_input": edit}


def test_budget_guard_asks_before_a_budget_rises() -> None:
    result = hook("budget-guard", patch_limit_edit(+1))
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "ask"
    assert "PATCH_LIMIT from" in decision["permissionDecisionReason"]


def test_budget_guard_lets_a_budget_fall() -> None:
    assert hook("budget-guard", patch_limit_edit(-1)).stdout == ""


def codex_event(body: str) -> dict[str, object]:
    return {
        "cwd": str(ROOT / "tests"),
        "tool_name": "apply_patch",
        "tool_input": {"command": f"*** Begin Patch\n{body}\n*** End Patch"},
    }


def test_codex_checks_budget_in_the_second_file_and_allows_decreases() -> None:
    edit = patch_limit_edit(1)["tool_input"]
    assert isinstance(edit, dict)
    body = (
        "*** Add File: notes.txt\n+hello\n"
        f"*** Update File: {BUDGETS.name}\n@@\n-{edit['old_string']}\n+{edit['new_string']}"
    )
    result = hook("budget-guard", codex_event(body))
    assert result.returncode == 2
    assert "PATCH_LIMIT from" in result.stderr
    lower = hook("budget-guard", codex_event(body.replace(edit["new_string"], "PATCH_LIMIT = 0")))
    assert (lower.returncode, lower.stdout, lower.stderr) == (0, "", "")


@pytest.mark.parametrize("header", ["Add File", "Update File", "Delete File", "Move to"])
def test_codex_blocks_frozen_paths(header: str) -> None:
    body = f"*** Update File: other.json\n*** {header}: size_baseline.json"
    result = hook("budget-guard", codex_event(body))
    assert result.returncode == 2
    assert "tests/size_baseline.json" in result.stderr


def test_budget_guard_asks_before_a_frozen_baseline_changes() -> None:
    event = {
        "tool_name": "Write",
        "tool_input": {"file_path": str(ROOT / "tests/size_baseline.json"), "content": "{}"},
    }
    assert json.loads(hook("budget-guard", event).stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_budget_guard_ignores_production_code() -> None:
    edit = {
        "file_path": str(ROOT / "lib/dokimos/__init__.py"),
        "old_string": "x",
        "new_string": "LINE_LIMIT = 99_999",
    }
    assert hook("budget-guard", {"tool_name": "Edit", "tool_input": edit}).stdout == ""


def test_stop_hook_sends_the_agent_back_only_once() -> None:
    result = hook("check-before-stop", {"stop_hook_active": True})
    assert (result.returncode, result.stderr) == (0, "")


def test_lint_hook_returns_ruff_errors_to_the_agent() -> None:
    probe = ROOT / f"zz_lint_probe_{uuid.uuid4().hex}.py"
    probe.write_text("import os\n")
    try:
        result = hook("lint-edited", {"tool_name": "Write", "tool_input": {"file_path": str(probe)}})
    finally:
        probe.unlink()
    assert result.returncode == 2
    assert "F401" in result.stderr


def test_codex_lints_all_remaining_python_files() -> None:
    first, second = (ROOT / f"zz probe {uuid.uuid4().hex}.py" for _ in range(2))
    try:
        first.write_text("import os\n")
        second.write_text("import sys\n")
        body = (
            "*** Delete File: gone.py\n"
            f"*** Update File: ../{first.name}\n@@\n+import os\n"
            f"*** Add File: {second}\n+import sys"
        )
        result = hook("lint-edited", codex_event(body))
    finally:
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)
    assert result.returncode == 2
    assert first.name in result.stderr and second.name in result.stderr
    assert "gone.py" not in result.stderr


def test_codex_runs_the_same_project_hooks_as_claude() -> None:
    def scripts(path: str) -> dict[str, list[str]]:
        events = json.loads((ROOT / path).read_text())["hooks"]
        commands = {
            event: [h["command"] for group in groups for h in group["hooks"]]
            for event, groups in events.items()
        }
        return {
            event: [re.findall(r"scripts/[\w-]+", c)[0] for c in found] for event, found in commands.items()
        }

    assert scripts(".codex/hooks.json") == scripts(".claude/settings.json")


def test_mutation_report_targets_only_changed_functions(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)  # noqa: S603, S607 - temp repo

    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "mutate-changed").write_bytes((ROOT / "scripts" / "mutate-changed").read_bytes())
    package = tmp_path / "lib" / "dokimos" / "core"
    package.mkdir(parents=True)
    init = package / "__init__.py"
    init.write_text(
        "def kept():\n    # old note\n    return 1\n\ndef quiet():\n    return 2  # pragma: no mutate\n"
    )
    module = package / "rules.py"
    module.write_text(
        "def kept():\n    return 1\n\n\nclass Rule:\n    def check(self):\n        x = 1\n        return x\n"
    )
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "code")
    init.write_text(init.read_text().replace("old note", "updated note\n    # more detail"))
    module.write_text(module.read_text().replace("        x = 1\n", ""))
    (package / "new.py").write_text("async def fresh():\n    return 2\n")
    command = [sys.executable, "-I", str(tmp_path / "scripts" / "mutate-changed"), "--list", "HEAD"]
    listed = subprocess.run(command, capture_output=True, text=True, check=True).stdout.split()  # noqa: S603 - temp copy
    assert listed == ["dokimos.core.new.x_fresh__mutmut_*", "dokimos.core.rules.xǁRuleǁcheck__mutmut_*"]
    init.write_text(init.read_text().replace("updated note", "pragma: no mutate"))
    updated = subprocess.check_output(command, text=True).split()  # noqa: S603 - temp copy
    assert updated == ["dokimos.core.x_kept__mutmut_*", *listed]


@pytest.fixture
def mutation_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import os

    from sample_code import fixture_git

    script = tmp_path / "scripts/mutate-changed"
    script.parent.mkdir()
    script.write_bytes((ROOT / "scripts/mutate-changed").read_bytes())
    project = tmp_path / "pyproject.toml"
    project.write_text('[tool.mutmut]\nsource_paths = ["src/dokimos"]\nalso_copy = ["lib", "uv.lock"]\n')
    package = tmp_path / "lib/dokimos"
    package.mkdir(parents=True)
    other = package / "other.py"
    other.write_text("def other(): return 0\n")
    fixture_git(tmp_path, "add", ".")
    fixture_git(tmp_path, "commit", "-m", "base")
    other.write_text("def other(): return 3\n")
    fixture_git(tmp_path, "commit", "-am", "second base")
    module = package / "__init__.py"
    module.write_text("def answer(): return 1\n")
    test = tmp_path / "tests/test_answer.py"
    test.parent.mkdir()
    test.write_text("def test_answer(): assert True\n")
    uv = tmp_path / "uv"
    uv.write_text(f"""#!{sys.executable}
import os, sys, tomllib
from pathlib import Path
state = os.getenv('FAKE_STATE', 'killed')
if 'python' in sys.argv:
    if state == 'probe-failed':
        sys.exit(1)
    print(os.getenv('RUNTIME', 'Python 3.12 mutmut 3.10'))
elif 'run' in sys.argv[sys.argv.index('mutmut')+1:]:
    config = tomllib.loads(Path('pyproject.toml').read_text())['tool']['mutmut']
    expected = ['src/dokimos/__init__.py']
    if 'dokimos.other.x_other__mutmut_*' in sys.argv:
        expected.append('src/dokimos/other.py')
    assert config['only_mutate'] == expected
    assert Path('src/dokimos/other.py').exists()
    Path('mutants').mkdir(exist_ok=True)
    Path('mutants/mutmut-stats.json').touch()
    if state == 'stopped':
        print('Stopping...')
    print('Mutant results')
    print('--------------')
    print('🎉' if state == 'killed' else '🙁', 'dokimos.x_answer__mutmut_1')
    if 'dokimos.x_quiet__mutmut_*' in sys.argv:
        print('🫥 dokimos.x_quiet__mutmut_1')
    if state == 'partial':
        print('🎉 dokimos.x_answer__mutmut_2')
elif 'show' in sys.argv:
    if state == 'missing-diff':
        sys.exit(1)
    print('# dokimos.x_answer__mutmut_1: survived')
    print('--- src/dokimos/__init__.py')
    print('+++ src/dokimos/__init__.py')
    print('@@ -1 +1 @@')
    print('-def answer(): return 1')
    print('+def answer(): return 2')
else:
    if state == 'disagree':
        state = 'killed'
    if state in ('partial', 'missing-diff', 'stopped'):
        state = 'survived'
    print('dokimos.x_answer__mutmut_1:', state)
    print('dokimos.x_quiet__mutmut_1: no tests')
""")
    uv.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    return tmp_path


def run_mutation(root: Path, base: str = "HEAD") -> str:
    return subprocess.check_output(  # noqa: S603 - isolated script with a local uv stand-in
        [sys.executable, "-I", str(root / "scripts/mutate-changed"), base], text=True, timeout=10
    )


def test_mutation_retries_use_only_matching_inputs(
    mutation_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sample_code import fixture_git

    root = mutation_project
    linked = root / "linked"
    module = root / "lib/dokimos/__init__.py"
    test = root / "tests/test_answer.py"
    fixture_git(root, "worktree", "add", "--detach", str(linked))
    (linked / "lib/dokimos/__init__.py").write_bytes(module.read_bytes())
    (linked / "tests").mkdir()
    (linked / "tests/test_answer.py").write_bytes(test.read_bytes())
    monkeypatch.setenv("FAKE_STATE", "survived")
    fresh = run_mutation(root)
    assert "Discovering tests" in fresh
    assert "+def answer(): return 2" in fresh
    monkeypatch.delenv("FAKE_STATE")
    cached = run_mutation(linked)
    assert cached == "Reusing mutation results.\n" + fresh.split("\n", 2)[2]
    assert not (linked / "mutants/changed").exists()
    assert "Discovering tests" in run_mutation(root, "HEAD^")
    assert "Reusing mutation results" in run_mutation(root)
    test.unlink()
    assert "Discovering tests" in run_mutation(root)
    module.write_text("def answer(): return 2\n")
    assert "Discovering tests" in run_mutation(root)
    (root / "uv.lock").write_text("version = 1")
    assert "Discovering tests" in run_mutation(root)
    monkeypatch.setenv("RUNTIME", "Python 3.12 mutmut 3.11")
    assert "Discovering tests" in run_mutation(root)
    assert "only_mutate" not in (root / "pyproject.toml").read_text()


def test_damaged_mutation_report_runs_again(mutation_project: Path) -> None:
    first = run_mutation(mutation_project)
    (report,) = (mutation_project / ".git/dokimos-mutations").iterdir()
    assert not report.stat().st_mode & 0o077
    report.write_bytes(report.read_bytes()[:-1])
    assert check_report(mutation_project).returncode
    retried = run_mutation(mutation_project)
    assert "Reusing test discovery" in retried
    assert first.splitlines()[-1] in retried


def test_mutation_targets_in_the_same_file_share_discovery_only(mutation_project: Path) -> None:
    from sample_code import fixture_git

    module = mutation_project / "lib/dokimos/__init__.py"
    module.write_text("def quiet(): return 1\n")
    fixture_git(mutation_project, "add", str(module))
    fixture_git(mutation_project, "commit", "-m", "add quiet")
    module.write_text("def quiet(): return 1\ndef answer(): return 1\n")
    assert "x_quiet" not in run_mutation(mutation_project)
    assert check_report(mutation_project, "HEAD^").returncode
    both = run_mutation(mutation_project, "HEAD^")
    assert "Reusing test discovery" in both
    assert "No in-process test reaches:\n  dokimos.x_quiet" in both


@pytest.mark.parametrize(
    "state", ["partial", "stopped", "disagree", "not checked", "missing-diff", "timeout"]
)
def test_incomplete_mutation_runs_are_retried(
    mutation_project: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    monkeypatch.setenv("FAKE_STATE", state)
    with pytest.raises(subprocess.CalledProcessError):
        run_mutation(mutation_project)
    assert check_report(mutation_project).returncode
    monkeypatch.delenv("FAKE_STATE")
    assert "Discovering tests" in run_mutation(mutation_project)


def test_mutation_probe_explains_setup_failure(
    mutation_project: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FAKE_STATE", "probe-failed")
    with pytest.raises(subprocess.CalledProcessError):
        run_mutation(mutation_project)
    error = capfd.readouterr().err
    assert "scripts/check-env" in error and "Traceback" not in error


def check_report(root: Path, base: str = "HEAD") -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - isolated script with a local uv stand-in
        [sys.executable, "-I", "scripts/mutate-changed", "--check", base],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=10,
    )


def test_check_requires_a_verified_report_without_starting_mutations(
    mutation_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = mutation_project
    missing = check_report(root)
    assert missing.returncode and "scripts/mutate-changed HEAD" in missing.stderr
    assert not (root / "mutants").exists()
    monkeypatch.setenv("FAKE_STATE", "survived")
    run_mutation(root)
    assert check_report(root).returncode == 0
    for rel in ("lib/dokimos/__init__.py", "tests/test_answer.py", "pyproject.toml"):
        path = root / rel
        original = path.read_text()
        path.write_text(original + "# changed\n")
        assert check_report(root).returncode
        path.write_text(original)
    assert check_report(root).returncode == 0
    (root / "lib/dokimos/__init__.py").unlink()
    assert "No changed functions" in check_report(root).stdout
