"""The Claude Code hooks in `.claude/settings.json`, run the way Claude Code runs them."""

import json
import re
import subprocess
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path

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


def test_mutation_report_targets_only_changed_functions(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)  # noqa: S603, S607 - temp repo

    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "mutate-changed").write_bytes((ROOT / "scripts" / "mutate-changed").read_bytes())
    package = tmp_path / "lib" / "dokimos" / "core"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("def kept():\n    return 1\n")
    module = package / "rules.py"
    module.write_text(
        "def kept():\n    return 1\n\n\nclass Rule:\n    def check(self):\n        x = 1\n        return x\n"
    )
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "code")
    module.write_text(module.read_text().replace("        x = 1\n", ""))
    (package / "new.py").write_text("async def fresh():\n    return 2\n")
    command = [sys.executable, "-I", str(tmp_path / "scripts" / "mutate-changed"), "--list", "HEAD"]
    listed = subprocess.run(command, capture_output=True, text=True, check=True).stdout.split()  # noqa: S603 - temp copy
    assert listed == ["dokimos.core.new.x_fresh__mutmut_*", "dokimos.core.rules.xǁRuleǁcheck__mutmut_*"]
