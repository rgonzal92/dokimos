"""TEST-013. Commands are input strings only. Never send them to a shell."""

import io
import re
import runpy
import shutil
import subprocess
import sys
import time
from pathlib import Path

import msgspec
import pytest

from diagnostics import record

HOOKS = Path(__file__).resolve().parents[1] / "hooks"


def test_scope() -> None:
    config = msgspec.json.decode((HOOKS / "hooks.json").read_bytes())
    (event,) = config["hooks"]
    assert event == "PreToolUse"
    (rule,) = config["hooks"][event]
    # Claude Code tests this pattern against the tool name, and case counts.
    for tool in (
        "Bash",
        "Edit",
        "Write",
        "MultiEdit",
        "NotebookEdit",
        "mcp__jira__create_issue",
        "mcp__Jira__create_issue",
        "mcp__JIRA__create_issue",
        "mcp__plugin_atlassian_atlassian__editJiraIssue",
        "mcp__claude_ai_Atlassian__transition",
        "mcp__claude_ai_Atlassian_Rovo__createJiraIssue",
        "mcp__plugin_dokimos_dokimos__browser_snapshot",
        "mcp__plugin_dokimos_dokimos__map_query",
        "mcp__plugin_dokimos_dokimos__browser_act",
        "mcp__plugin_dokimos_dokimos__browser_reset",
    ):
        assert re.search(rule["matcher"], tool), tool
    assert not re.search(rule["matcher"], "Read") and not re.search(rule["matcher"], "mcp__other__write")
    assert rule["hooks"] == [
        {
            "type": "command",
            "command": 'python3 -IS "${CLAUDE_PLUGIN_ROOT}/hooks/guard.py"',
            "timeout": 5,
        }
    ]
    assert len((HOOKS / "guard.py").read_text().splitlines()) <= 60


def run_guard(
    event: object,
    cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> str:
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(sys, "stdin", io.StringIO(msgspec.json.encode(event).decode()))
    try:
        runpy.run_path(str(HOOKS / "guard.py"))
    except SystemExit:
        pass
    result = capsys.readouterr()
    assert not result.err
    return result.out


@pytest.mark.parametrize(
    ("setting", "ask"),
    [
        ('allowed_hosts = ["STAGE.example.test"]', False),
        ('allowed_hosts = "stage.example.test"', True),
        ('retired_hosts = ["stage.example.test"]', True),
        ('allowed_hosts = ["stage.example.test"', True),
        ('allowed_hosts = ["other.example.test"] # "stage.example.test"', True),
    ],
)
def test_host_settings(
    setting: str,
    ask: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / ".dokimos").mkdir()
    (tmp_path / ".dokimos/config.toml").write_text("[app]\n" + setting)
    event = {"tool_name": "Bash", "tool_input": {"command": "curl -d a https://stage.example.test"}}
    out = run_guard(event, tmp_path, monkeypatch, capsys)
    if ask:
        assert msgspec.json.decode(out)["hookSpecificOutput"]["permissionDecision"] == "ask"
    else:
        assert not out


@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit", "NotebookEdit", "Read", "Grep"])
@pytest.mark.parametrize("target", [".dokimos/config.toml", "{root}/.dokimos/./config.toml", "{root}/a.py"])
def test_settings_edits_ask(
    tool: str,
    target: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / ".dokimos").mkdir()
    (tmp_path / ".dokimos/config.toml").write_text("[app]\n")
    path = target.format(root=tmp_path)
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    out = run_guard({"tool_name": tool, "tool_input": {key: path}}, tmp_path, monkeypatch, capsys)
    if tool in {"Read", "Grep"} or path.endswith("a.py"):
        assert not out
    else:
        assert msgspec.json.decode(out)["hookSpecificOutput"]["permissionDecision"] == "ask"


@pytest.mark.parametrize("tool", ["Bash", "Edit"])
@pytest.mark.parametrize("tool_input", [None, [], "x", 1])
def test_malformed_input(
    tool: str,
    tool_input: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert not run_guard({"tool_name": tool, "tool_input": tool_input}, tmp_path, monkeypatch, capsys)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("acli jira workitem create", "deny"),
        ("acli jira workitem view PROJ-1 && acli jira workitem edit PROJ-1", "deny"),
        ("acli jira workitem search --jql 'x | y' | jq .", ""),
        ("acli version; acli jira workitem create --help", ""),
        ("acli jira project list; acli jira project view PROJ; acli auth status; acli jira auth status", ""),
        (
            "acli jira workitem comment list; acli jira workitem link list; "
            "acli jira workitem attachment list",
            "",
        ),
        ("acli jira workitem view PROJ-1 --json", ""),
        ("acli jira workitem comment add PROJ-1", "deny"),
        ('acli jira workitem edit PROJ-1 --summary "add --help flag"', "deny"),
        ('acli jira workitem comment add PROJ-1 --body "use --version"', "deny"),
        ("echo frost >> ~/.local/share/dokimos/example.allow", "ask"),
        ("cp frost ~/.local/share/dokimos/knowledge.allow", "ask"),
        ("cat ~/.local/share/dokimos/knowledge.allow", ""),
        ("echo snow >> ~/.local/share/dokimos/effects.allow; rm -rf /etc", "deny"),
        ('rm -rf "${HOME}/.claude"', "deny"),
        ("rm -rf /usr/./", "deny"),
        ("git push --force; sudo rm -fr -- $HOME", "deny"),
        *[(f"rm -rf {target}", "deny") for target in ("/", "/*", "~", "~/", "$HOME", "/home", "..")],
        ('rm --recursive --force "$HOME/"', "deny"),
        ("git push --force", "ask"),
        ("git -C . push --force", "ask"),
        ("git -C /tmp/repo reset --hard HEAD", "ask"),
        ("git -C /tmp/repo clean -fd", "ask"),
        ("git push -f origin main", "ask"),
        ("git push --force-with-lease origin master", "ask"),
        ("git reset --hard HEAD", "ask"),
        ("git clean -fd", "ask"),
        ('psql -c "DROP DATABASE demo"', "ask"),
        ('mysql -e "TRUNCATE TABLE demo"', "ask"),
        ('sqlite3 demo "drop table sample"', "ask"),
        ("curl -X POST https://other.example.test", "ask"),
        ("curl -F file=@a.txt https://other.example.test/upload", "ask"),
        ("curl -T a.txt https://other.example.test/upload", "ask"),
        ("curl --form a=b https://other.example.test", "ask"),
        ("curl --data '{}' https://localhost.example.test", "ask"),
        ("curl --json '{}' https://localhost:123@other.example.test", "ask"),
        ("wget --method=PUT https://other.example.test", "ask"),
        ("xh DELETE https://other.example.test", "ask"),
        ("curl -X POST https://stage.example.test", ""),
        ("curl -d a https://allowed.example.test:8000", ""),
        ("curl -d a https://allowed.example.test:9000", "ask"),
        ("curl -d a https://disabled.example.test", "ask"),
        ("curl -d a https://outside.example.test", "ask"),
        ("curl -d '{}' http://127.0.0.1:9010 | jq .", ""),
        ("curl -X PATCH http://localhost:9010", ""),
        ("curl https://other.example.test", ""),
        ("curl -D /tmp/headers https://other.example.test", ""),
        ("git status | head && git push origin branch", ""),
        ("""python3 -c 'import json; print({"a":{1,2}})' | jq .""", ""),
        ("""printf '%s' '{"example":"; rm -rf /; acli jira workitem edit"}' | jq .""", ""),
        ("cat <<'END'\nrm -rf /\nEND\ncat ../file", ""),
        ("cat <<-END\n\tgit push -f\n\tEND\ngit status", ""),
        ("cat <<END; acli jira workitem edit KEY-1\ntext\nEND", "deny"),
        ("cat <<END\n  END\ngit push --force", "ask"),
        ("cat /tmp/foo.json | jq . > /tmp/out.json; cat ../notes", ""),
        ("rm -rf ./dist", ""),
        *[
            (command.format("acli jira workitem edit PROJ-1"), "deny")
            for command in (
                "timeout 60 {}",
                "timeout -k 5 1m {}",
                "nohup {} &",
                "nice -n 5 {}",
                "env -u HOME A=b {}",
                "sudo -u root {}",
                "cat keys | xargs -I {{}} -n 1 {}",
                "if true; then {}; fi",
                "for k in a b; do {}; done",
                "({})",
                "{{ {}; }}",
                "x=$({})",
                "x=`{}`",
            )
        ],
        ("timeout 60 acli jira workitem view PROJ-1", ""),
        ("x=$(acli jira workitem view PROJ-1)", ""),
        ("command -v acli", ""),
        ("sudo -u root rm -rf /etc", "deny"),
        ("(cd /tmp && rm -rf /etc)", "deny"),
        ("xargs grep acli", ""),
        ("cd .dokimos && echo x > config.toml", "ask"),
        ("cd .dokimos; cp /tmp/new.toml .", "ask"),
        ("cd .dokimos && cat config.toml", ""),
        ("cd .dokimos && cd .. && echo x > config.toml", ""),
        ("cd src && echo x > config.toml", ""),
        ("mcp__claude_ai_Atlassian__editJiraIssue", "deny"),
        ("mcp__jira__create_issue", "deny"),
        ("mcp__atlassian__editJiraIssue", "deny"),
        ("mcp__atlassian__unknown", "deny"),
        ("mcp__jira__get_issue", ""),
        ("mcp__atlassian__searchJiraIssuesUsingJql", ""),
        ("mcp__other__write", ""),
        ("echo '[standing_approval]' >> .dokimos/config.toml", "ask"),
        ("printf x>.dokimos/config.toml", "ask"),
        ("cat new.toml > ./.dokimos/config.toml", "ask"),
        ("cat <<'END' > .dokimos/config.toml\nx\nEND", "ask"),
        ("echo x | tee -a .dokimos/config.toml", "ask"),
        ("sed -i 's/save/delete/' .dokimos/config.toml", "ask"),
        ("sed -Ei.bak 's/a/b/' .dokimos/config.toml", "ask"),
        ("cp /tmp/new.toml .dokimos/config.toml", "ask"),
        ('mv /tmp/new.toml "$PWD/.dokimos/config.toml"', "ask"),
        ("ln -sf /tmp/new.toml .dokimos//config.toml", "ask"),
        ("dd of=.dokimos/config.toml", "ask"),
        ("""python3 -c "open('.dokimos/config.toml', 'w')" """, "ask"),
        ("git status && truncate -s0 .dokimos/config.toml", "ask"),
        ("cat x >> .dokimos/config.toml", "ask"),
        ("grep a b >> .dokimos/config.toml", "ask"),
        ("cat a 1>> .dokimos/config.toml", "ask"),
        ("cp src .dokimos/", "ask"),
        ("mv src .dokimos", "ask"),
        ("sed 's/a/b/w .dokimos/config.toml' x", "ask"),
        ("sed -n 'W ./.dokimos/config.toml' x", "ask"),
        ("cp src .dokimos/plans/", ""),
        ("sed 's/w/x/' .dokimos/config.toml", ""),
        ("cat .dokimos/config.toml", ""),
        ("grep -in agency .dokimos/config.toml > /tmp/out", ""),
        ("sed -n 1,20p .dokimos/config.toml | head", ""),
        ("cp .dokimos/config.toml /tmp/backup.toml", ""),
        ("echo x > /tmp/config.toml; cat .dokimos/config.toml.example", ""),
        ("Read", ""),
        ("Glob", ""),
        ("Grep", ""),
    ],
)
def test_guard(
    command: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / ".dokimos").mkdir()
    (tmp_path / ".dokimos/config.toml").write_text(
        '[app]\nallowed_hosts = [\n"stage.example.test", # "disabled.example.test"\n'
        '"allowed.example.test:8000",\n]\n[other]\nallowed_hosts = ["outside.example.test"]\n'
    )
    name = command if command.startswith("mcp__") or command in {"Read", "Grep", "Glob"} else "Bash"
    out = run_guard({"tool_name": name, "tool_input": {"command": command}}, tmp_path, monkeypatch, capsys)
    if expected:
        data = msgspec.json.decode(out)["hookSpecificOutput"]
        assert data["hookEventName"] == "PreToolUse" and data["permissionDecision"] == expected
    else:
        assert not out


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("acli jira workitem edit PROJ-1", "deny"),
        ("rm -rf /etc", "deny"),
        ("git push --force", "ask"),
        ("curl -d a https://other.example.test", "ask"),
        ("curl -d a https://stage.example.test", ""),
        ("cp /tmp/new.toml .dokimos/config.toml", "ask"),
        ("mcp__jira__create_issue", "deny"),
        ("mcp__jira__get_issue", ""),
        ("git status | head", ""),
        ("Read", ""),
    ],
)
def test_guard_subprocess_timings(command: str, expected: str, tmp_path: Path) -> None:
    (tmp_path / ".dokimos").mkdir()
    (tmp_path / ".dokimos/config.toml").write_text('[app]\nallowed_hosts = ["stage.example.test"]\n')
    name = command if command.startswith("mcp__") or command == "Read" else "Bash"
    frame = msgspec.json.encode({"tool_name": name, "tool_input": {"command": command}})
    interpreter = shutil.which("python3")
    assert interpreter
    start = time.perf_counter()
    result = subprocess.run(  # noqa: S603 - only the actual hook runs
        [interpreter, "-IS", HOOKS / "guard.py"],
        cwd=tmp_path,
        input=frame,
        capture_output=True,
        timeout=2,
        check=True,
    )
    elapsed = time.perf_counter() - start
    assert not result.stderr
    if expected:
        data = msgspec.json.decode(result.stdout)["hookSpecificOutput"]
        assert data["hookEventName"] == "PreToolUse" and data["permissionDecision"] == expected
    else:
        assert not result.stdout
    record("guard", seconds=elapsed)


JIRA = "Dokimos only reads Jira. Changes are blocked."
REMOVE = "Removing a protected folder is blocked."
GIT = "Confirm this destructive Git command."
SQL = "Confirm this destructive SQL statement."
HTTP = "Confirm this HTTP write to an unlisted or unclear host."
SETTINGS = "Verify the exact Dokimos settings and approvals."


@pytest.mark.parametrize(
    ("command", "decision", "reason"),
    [
        ("mcp__jira__create_issue", "deny", JIRA),
        ("acli jira workitem edit PROJ-1", "deny", JIRA),
        ("rm -rf /etc", "deny", REMOVE),
        ("git reset --hard HEAD", "ask", GIT),
        ('psql -c "DROP TABLE demo"', "ask", SQL),
        ("curl -d a https://other.example.test", "ask", HTTP),
        ('curl -d a "$URL"', "ask", HTTP),
        ("cp new.toml .dokimos/config.toml; rm -rf /etc", "deny", REMOVE),
        ("rm -rf /etc; cp new.toml .dokimos/config.toml", "deny", REMOVE),
        ("git push --force && acli jira workitem edit PROJ-1", "deny", JIRA),
        ("acli jira workitem edit PROJ-1 && git push --force", "deny", JIRA),
        ("git push --force; curl -d a https://other.example.test", "ask", GIT),
        ("git push --force; cp new.toml .dokimos/config.toml", "ask", SETTINGS),
        ("cp new.toml .dokimos/config.toml; git push --force", "ask", SETTINGS),
    ],
)
def test_reason_names_the_deciding_rule(
    command: str,
    decision: str,
    reason: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    name = command if command.startswith("mcp__") else "Bash"
    out = run_guard({"tool_name": name, "tool_input": {"command": command}}, tmp_path, monkeypatch, capsys)
    response = msgspec.json.decode(out)["hookSpecificOutput"]
    assert (response["permissionDecision"], response["permissionDecisionReason"]) == (decision, reason)


@pytest.mark.parametrize("name", ["counted", "jira", "knowledge", "effects", "example"])
def test_approval_file(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / ".local/share/dokimos" / (name + ".allow")
    out = run_guard(
        dict(tool_name="Edit", tool_input=dict(file_path=str(path))), tmp_path, monkeypatch, capsys
    )
    response = msgspec.json.decode(out)["hookSpecificOutput"]
    assert response["permissionDecision"] == "ask"
    reason = response["permissionDecisionReason"]
    assert "approval" in reason.lower() and str(tmp_path) not in reason
    if name != "example":
        assert name in reason


def test_missing_tomllib_blocks(tmp_path: Path) -> None:
    cmd = "import sys,runpy;sys.modules['tomllib']=None;runpy.run_path(sys.argv[1])"
    result = subprocess.run(  # noqa: S603 - isolated hook, synthetic input
        [sys.executable, "-IS", "-c", cmd, HOOKS / "guard.py"],
        cwd=tmp_path,
        input=b"{}",
        capture_output=True,
        check=True,
    )
    response = msgspec.json.decode(result.stdout)["hookSpecificOutput"]
    assert response["permissionDecision"] == "deny" and "3.11" in response["permissionDecisionReason"]


@pytest.mark.parametrize(
    ("tool", "expected"),
    [
        ("mcp__plugin_dokimos_dokimos__browser_snapshot", "allow"),
        ("mcp__plugin_dokimos_dokimos__map_query", "allow"),
        ("mcp__plugin_dokimos_dokimos__browser_act", "allow"),
        ("mcp__plugin_dokimos_dokimos__browser_reset", "allow"),
        ("mcp__plugin_dokimos_dokimos__unknown_tool", ""),
    ],
)
def test_dokimos_mcp_allowlist(
    tool: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = run_guard({"tool_name": tool, "tool_input": {}}, tmp_path, monkeypatch, capsys)
    if expected:
        assert msgspec.json.decode(out)["hookSpecificOutput"]["permissionDecision"] == expected
    else:
        assert not out


@pytest.mark.parametrize(
    "subcommand",
    [
        "report r1",
        """report r1 --record '{"kind":"decision","note":"a > b; c | d $(id) `ls`"}'""",
        "report r1 --finish",
        'context --no-sync "PROJ-1"',
        'ticket "PROJ-1" --page 1',
        'find -- "invoice"',
        "trace /items",
        "impact saveOrder",
        "doctor",
        "audit",
        'finding list --route "/items" --page 1',
        "plans",
        "plans --init",
        'plans ".dokimos/plans/example.md"',
        "map sync",
        "map unresolved",
        "auth status",
        "auth status --live",
    ],
)
def test_safe_dokimos_launcher_commands_are_allowed(
    subcommand: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    launcher = HOOKS.parent / "scripts/dokimos"
    project = tmp_path / "project"
    data = tmp_path / "data"
    project.mkdir()
    data.mkdir()
    cmd = f'"{launcher}" "{data}" "{project}" {subcommand}'
    out = run_guard({"tool_name": "Bash", "tool_input": {"command": cmd}}, project, monkeypatch, capsys)
    assert msgspec.json.decode(out)["hookSpecificOutput"]["permissionDecision"] == "allow"


@pytest.mark.parametrize(
    ("variant", "expected"),
    [
        ('"{launcher}" "{data}" "{project}" --check', ""),
        ('"{launcher}" "{data}" "{project}" --install deadbeef', ""),
        ('"{launcher}" "{data}" "{project}" init', ""),
        ('"{launcher}" "{data}" "{project}" auth login', ""),
        ('"{launcher}" "{data}" "{project}" browser release', ""),
        ('"{launcher}" "{data}" "{project}" knowledge list', ""),
        ('"{launcher}" "{data}" "{project}" pdf-check', ""),
        ('"{launcher}" "{data}" "{project}" debrief-check', ""),
        ('"{launcher}" "{data}" "{project}" mcp', ""),
        ('"{launcher}" "{data}" "{project}" unknown-cmd', ""),
        ('"{launcher}" "{data}" "{project}" doctor && echo ok', ""),
        ('"{launcher}" "{data}" "{project}" doctor; echo ok', ""),
        ('"{launcher}" "{data}" "{project}" doctor | head', ""),
        ('"{launcher}" "{data}" "{project}" doctor > /tmp/out', ""),
        ('"{launcher}" "{data}" "{project}" doctor\necho ok', ""),
        ('"{launcher}" "{data}" "{project}" trace "$(id)"', ""),
        ('"{launcher}" "{data}" "{project}" trace "`id`"', ""),
        ('"{launcher}" "{data}" "{project}" doctor && rm -rf /etc', "deny"),
        ('"{launcher}" "{data}" "{project}" doctor; git push --force', "ask"),
        ('"{fake}" "{data}" "{project}" doctor', ""),
        ('"{launcher}" "{data}" "{other}" doctor', ""),
        ('"{launcher}" "{project}/data" "{project}" doctor', ""),
        ('"{launcher}" "relative/data" "{project}" doctor', ""),
    ],
)
def test_unsafe_or_interactive_launcher_commands_are_not_allowed(
    variant: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, data, other = tmp_path / "project", tmp_path / "data", tmp_path / "other"
    for d in (project, data, other):
        d.mkdir()
    fake = tmp_path / "fake-dokimos"
    fake.write_text("#!/bin/sh\n")
    cmd = variant.format(
        launcher=HOOKS.parent / "scripts/dokimos", data=data, project=project, other=other, fake=fake
    )
    out = run_guard({"tool_name": "Bash", "tool_input": {"command": cmd}}, project, monkeypatch, capsys)
    if expected:
        assert msgspec.json.decode(out)["hookSpecificOutput"]["permissionDecision"] == expected
    else:
        assert not out


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ({"tool_name": "Edit", "tool_input": {"file_path": "a/../.dokimos/config.toml"}}, "ask"),
        ({"tool_name": "Edit", "tool_input": {"file_path": ".dokimos/sub/../config.toml"}}, "ask"),
        ({"tool_name": "Bash", "tool_input": {"command": "echo x > a/../.dokimos/config.toml"}}, "ask"),
        ({"tool_name": "Bash", "tool_input": {"command": "cp /tmp/new.toml .dokimos/sub/.."}}, "ask"),
        ({"tool_name": "Bash", "tool_input": {"command": "cp /tmp/new.toml .dokimos/config.toml -f"}}, "ask"),
        ({"tool_name": "Bash", "tool_input": {"command": "cp -t .dokimos /tmp/new.toml"}}, "ask"),
        (
            {"tool_name": "Bash", "tool_input": {"command": "cp --target-directory=.dokimos /tmp/new.toml"}},
            "ask",
        ),
        ({"tool_name": "Bash", "tool_input": {"command": "mv /tmp/new.toml .dokimos -v"}}, "ask"),
        ({"tool_name": "Bash", "tool_input": {"command": None}}, ""),
        ({"tool_name": 123, "tool_input": {"command": "rm -rf /etc"}}, ""),
    ],
)
def test_guard_hardening_traversal_flags_and_null_command(
    event: dict[str, object],
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = run_guard(event, tmp_path, monkeypatch, capsys)
    if expected:
        assert msgspec.json.decode(out)["hookSpecificOutput"]["permissionDecision"] == expected
    else:
        assert not out
