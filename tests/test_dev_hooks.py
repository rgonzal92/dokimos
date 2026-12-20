"""The Claude Code hooks in `.claude/settings.json`, mirrored for Codex in `.codex/hooks.json`."""

import json
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path

import pytest

from sample_code import fixture_git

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


@pytest.mark.parametrize(("tool", "delta"), [("Edit", 1), ("Write", -1)])
def test_claude_asks_for_the_exact_production_cap(tool: str, delta: int) -> None:
    release = ROOT / "tests/check_release.py"
    current = re.search(r"^LINE_LIMIT = ([\d_]+)", release.read_text(), re.MULTILINE)
    assert current
    target = int(current[1]) + delta
    change = f"LINE_LIMIT = {target:_}"
    edit = dict(file_path=str(release), old_string=current[0], new_string=change, content=change)
    result = hook("budget-guard", {"tool_name": tool, "tool_input": edit})
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "ask"
    assert f"{target:,}" in decision["permissionDecisionReason"]
    assert "shrink" not in decision["permissionDecisionReason"]


def test_codex_cap_approval_is_specific_and_single_use(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("budget-guard", "hook_edits.py"):
        (scripts / name).write_bytes((ROOT / "scripts" / name).read_bytes())
    release = tmp_path / "tests/check_release.py"
    release.parent.mkdir()
    release.write_text("LINE_LIMIT = 16_000\n")
    fixture_git(tmp_path, "add", ".")

    def guard(**event: object) -> subprocess.CompletedProcess[str]:
        return hook(str(scripts / "budget-guard"), {"session_id": "session", "turn_id": "turn", **event})

    def cap_edit(value: str, extra: str = "") -> dict[str, object]:
        return codex_event(
            f"*** Update File: {release}\n@@\n-LINE_LIMIT = 16_000\n+LINE_LIMIT = {value}{extra}"
        )

    prompt = {"hook_event_name": "UserPromptSubmit", "prompt": "Approve line cap 17,000"}
    request = cap_edit("17_000")
    assert guard(**cap_edit("16_000")).returncode == 0
    assert guard(**cap_edit("15_000")).returncode == 2
    assert guard(**codex_event(f"*** Update File: {release}\n@@\n-LINE_LIMIT = 16_000")).returncode == 2
    assert guard(**codex_event(f"*** Delete File: {release}")).returncode == 2
    guard(hook_event_name="UserPromptSubmit", prompt="Do I need to approve line cap 17,000?")
    denied = guard(**request)
    assert denied.returncode == 2 and prompt["prompt"] in denied.stderr
    assert guard(**prompt).returncode == 0
    assert guard(**request, session_id="other").returncode == 2
    assert guard(**request, turn_id="later").returncode == 2
    assert guard(**cap_edit("18_000")).returncode == 2
    assert guard(**cap_edit("17_000 + 1")).returncode == 2
    moved = (
        f"*** Update File: {release}\n*** Move to: next.py\n@@\n-LINE_LIMIT = 16_000\n+LINE_LIMIT = 17_000"
    )
    assert guard(**codex_event(moved)).returncode == 2
    blocked = guard(**cap_edit("17_000", f"\n*** Update File: {release.parent}/size_baseline.json"))
    assert blocked.returncode == 2 and "size_baseline.json" in blocked.stderr
    assert guard(**request).returncode == 0
    assert guard(**request).returncode == 2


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

    codex = scripts(".codex/hooks.json")
    assert codex.pop("UserPromptSubmit") == ["scripts/budget-guard"]
    assert codex == scripts(".claude/settings.json")


@pytest.mark.parametrize("config", [".codex/hooks.json", ".claude/settings.json"])
def test_review_checks_the_pr_in_the_command_worktree(
    tmp_path: Path, config: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    groups = json.loads((ROOT / config).read_text())["hooks"]["PreToolUse"]
    tool = "exec_command" if config == ".codex/hooks.json" else "Bash"
    (guard,) = [h["command"] for g in groups if re.fullmatch(g["matcher"], tool) for h in g["hooks"]]
    assert any(re.fullmatch(g["matcher"], "Bash") and g["hooks"][0]["command"] == guard for g in groups)
    assert "scripts/check-before-review" in guard
    main, linked = tmp_path / "main", tmp_path / "linked"
    (main / "scripts").mkdir(parents=True)
    script = "scripts/check-before-review"
    (main / script).write_bytes((ROOT / script).read_bytes())
    fixture_git(main, "add", ".")
    fixture_git(main, "commit", "-m", "base")
    base = fixture_git(main, "rev-parse", "HEAD")
    fixture_git(main, "update-ref", "refs/remotes/origin/main", base)
    fixture_git(main, "remote", "add", "origin", str(main))
    fixture_git(main, "worktree", "add", "-b", "fix/answer", str(linked))
    answer = linked / "answer.py"
    answer.write_text("def answer(): return 2\n")
    fixture_git(linked, "add", "answer.py")
    fixture_git(linked, "commit", "-m", "change answer")
    head = fixture_git(linked, "rev-parse", "HEAD")
    gh = tmp_path / "gh"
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
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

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

    foreign = tmp_path / "other"
    fixture_git(foreign, "status")
    assert "worktree of this repository" in review("gh pr ready 42", cwd=foreign).stderr
    answer.write_text("")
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
        assert blocked.returncode == 2 and "clean worktree" in blocked.stderr
    fixture_git(linked, "restore", "answer.py")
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
