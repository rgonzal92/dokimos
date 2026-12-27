"""TEST-013. Commands are input strings only. Never send them to a shell."""

import io
import os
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
        "Read",
        "Grep",
        "Glob",
    ):
        assert re.search(rule["matcher"], tool), tool
    # Read must match exactly, or every other reading tool would start the Guard.
    for tool in (
        "mcp__other__write",
        "mcp__docs__Read",
        "ReadMcpResource",
        "mcp__example__Grep",
        "GlobFiles",
    ):
        assert not re.search(rule["matcher"], tool), tool
    assert rule["hooks"] == [
        {
            "type": "command",
            "command": "env -u NODE_OPTIONS -u NODE_PATH node "
            '"${CLAUDE_PLUGIN_ROOT}/dist/guard.mjs" || exit 2',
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
        *[
            (f"glab {command}", "")
            for command in (
                "release list",
                "release list -R team/web -F json 2>/dev/null",
                "-R team/web release view v1",
                "--repo=team/web release list | head",
                "api projects/team%2Fweb/deployments?status=success",
                "api 'projects/7/releases?per_page=5' --hostname gitlab.example.test --jq '.[] | .tag_name'",
                "api -X GET projects/:fullpath/deployments/7/merge_requests --paginate",
                "api -iXGET /projects/7/environments",
                "api --method=get projects/7/repository/commits/abc",
                "version",
                "--version",
                "--help",
                "release create --help",
                "variable set -h",
            )
        ],
        *[
            (f"glab {command}", "ask")
            for command in (
                "mr list",
                "ci status",
                "issue view 7",
                "api projects/7/variables",
                "api user",
                "api projects/7/releases/../variables",
                "api projects/7/releases/%2E%2E/variables",
                'api "projects/$P/releases"',
                "api https://other.example.test/api/v4/projects/7/releases",
            )
        ],
        *[
            (f"glab {command}", "deny")
            for command in (
                "release create v1",
                "release upload v1 a.zip",
                "release delete v1 -y",
                "-R team/web release delete v1",
                "--repo team/web release create v1",
                "--repo=team/web release create v1",
                "release -R team/web create v1",
                "release create v1 --notes --help",
                "release create --notes x --help",
                "--unknown release list",
                "ci run",
                "ci retry 7",
                "mr merge 7",
                "variable set A b",
                "variable list",
                "auth login",
                "auth status --show-token",
                "auth token",
                "config get token",
                "alias set co 'release create'",
                "alias list",
                "co v1",
                "token create",
                "$COMMAND",
                "api -X POST projects/7/releases",
                "api -XPOST projects/7/releases",
                "api -iXDELETE projects/7/releases/v1",
                "api -X=PUT projects/7/releases/v1",
                "api projects/7/releases --method POST",
                "api projects/7/releases --method=patch",
                'api projects/7/releases -X "$M"',
                "api projects/7/releases -X GET -X POST",
                "api projects/7/releases -f tag_name=v1",
                "api projects/7/releases -ftag_name=v1",
                "api projects/7/releases -F tag_name=v1",
                "api projects/7/releases --raw-field=tag_name=v1",
                "api projects/7/releases --field tag_name=v1",
                "api projects/7/releases --form a=b",
                "api projects/7/releases --input body.json",
                "api projects/7/releases -H 'X-HTTP-Method-Override: DELETE'",
                "api graphql -f query='mutation { x }'",
                "api /graphql",
            )
        ],
        ("/usr/bin/glab release create v1", "deny"),
        ('"glab" release create v1', "deny"),
        ("\\glab release create v1", "deny"),
        ("g'la'b release create v1", "deny"),
        ("GITLAB_HOST=gitlab.example.test glab release create v1", "deny"),
        ("glab release list; glab release create v1", "deny"),
        ("glab release list && timeout 9 glab ci run", "deny"),
        ('echo "$(glab release create v1)"', "deny"),
        ("echo x `glab auth token`", "deny"),
        ("echo $(glab release list)", ""),
        ("grep 'glab release create' notes.md", ""),
        ("command -v glab", ""),
        ("man glab", ""),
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
    interpreter = shutil.which("node")
    assert interpreter
    start = time.perf_counter()
    result = subprocess.run(  # noqa: S603 - only the actual hook runs
        [interpreter, HOOKS.parent / "dist/guard.mjs"],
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
GITLAB = "Dokimos only reads GitLab releases and deployments. Changes and credentials are blocked."
SETTINGS = "Verify the exact Dokimos settings and approvals."


@pytest.mark.parametrize(
    ("command", "decision", "reason"),
    [
        ("mcp__jira__create_issue", "deny", JIRA),
        ("acli jira workitem edit PROJ-1", "deny", JIRA),
        ("glab mr list; glab release delete v1", "deny", GITLAB),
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


@pytest.mark.parametrize("name", ["counted", "jira", "knowledge", "effects", "console", "example"])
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
        ('"{launcher}" "{data}" "{project}" auth login --no-verify', ""),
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


def read_decision(
    path: object, cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> str:
    out = run_guard({"tool_name": "Read", "tool_input": {"file_path": path}}, cwd, monkeypatch, capsys)
    return msgspec.json.decode(out)["hookSpecificOutput"]["permissionDecision"] if out else ""


def configure(project: Path, *roots: str) -> None:
    (project / ".dokimos").mkdir(parents=True, exist_ok=True)
    repos = "".join(f"[[repos]]\nid = 'r{i}'\nroot = '{root}'\n" for i, root in enumerate(roots))
    (project / ".dokimos/config.toml").write_text(repos)


def put(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    return path


PLUGIN = HOOKS.parent


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (PLUGIN / "skills/run/SKILL.md", "allow"),
        (PLUGIN / "skills/run/report.md", "allow"),
        (PLUGIN / "docs/adr/0008-guard-hook-enforces-read-only-jira.md", "allow"),
        (PLUGIN / "docs/knowledge.md", "allow"),
        (PLUGIN / "README.md", ""),
        (PLUGIN / "hooks/guard.py", "allow"),
        (PLUGIN / "lib/dokimos/__init__.py", "allow"),
        (PLUGIN / "GLOSSARY.md", "allow"),
        (PLUGIN / ".claude-plugin/plugin.json", "allow"),
        (PLUGIN / ".claude-plugin", ""),
        (PLUGIN / ".git", ""),
        (PLUGIN / "skills/run", ""),
        (PLUGIN / "skills/run/gone.md", ""),
        (f"{PLUGIN}/skills/../README.md", ""),
        (f"{PLUGIN}/skills/run/../run/SKILL.md", ""),
        (f"{PLUGIN}/skills//run/SKILL.md", ""),
        (f"{PLUGIN}/skills/run/SKILL.md ", ""),
        (f"{PLUGIN}/skills/run/SKILL.md\n", ""),
        ("skills/run/SKILL.md", ""),
        ("/skills/run/SKILL.md", ""),
        ("~/skills/run/SKILL.md", ""),
    ],
)
def test_only_shipped_plugin_paths_are_readable(
    path: object,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The hook's own path decides. A variable the workspace can set must not move the plugin.
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path))
    fake = put(tmp_path / "skills/run/SKILL.md")
    assert read_decision(str(path), tmp_path, monkeypatch, capsys) == expected
    assert read_decision(str(fake), tmp_path, monkeypatch, capsys) == ""


def test_plugin_guides_stay_readable_through_a_linked_plugin_folder(tmp_path: Path) -> None:
    copy = tmp_path / "real/plugin"
    shutil.copytree(HOOKS, copy / "hooks", ignore=shutil.ignore_patterns("__pycache__"))
    put(copy / "skills/run/SKILL.md")
    put(copy / "docs/.private.md")
    outside = put(tmp_path / "outside.md")
    (copy / "skills/run/linked.md").symlink_to(outside)
    (tmp_path / "plugin").symlink_to(copy)

    def ask(path: Path) -> bytes:
        result = subprocess.run(  # noqa: S603 - only the copied hook runs
            [sys.executable, "-IS", tmp_path / "plugin/hooks/guard.py"],
            cwd=tmp_path,
            input=msgspec.json.encode({"tool_name": "Read", "tool_input": {"file_path": str(path)}}),
            capture_output=True,
            check=True,
        )
        assert not result.stderr
        return result.stdout

    assert b'"allow"' in ask(tmp_path / "plugin/skills/run/SKILL.md")
    assert not ask(tmp_path / "plugin/skills/run/linked.md")
    assert not ask(tmp_path / "plugin/docs/.private.md")


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
def test_plugin_search_stays_inside_verified_paths(tool: str, tmp_path: Path) -> None:
    plugin = tmp_path / "plugin"
    shutil.copytree(HOOKS, plugin / "hooks", ignore=shutil.ignore_patterns("__pycache__"))
    folder = put(plugin / "docs/adr/guide.md").parent
    outside = put(tmp_path / "workspace/file.md")

    def decision(path: Path | str, pattern: str = "*.md", **extra: str) -> bytes:
        args = dict(path=str(path), pattern=pattern, **extra)
        event = dict(tool_name=tool, tool_input=args)
        result = subprocess.run(  # noqa: S603 - only the copied hook runs
            [sys.executable, "-IS", plugin / "hooks/guard.py"],
            cwd=tmp_path,
            input=msgspec.json.encode(event),
            capture_output=True,
            check=True,
            timeout=5,
        )
        assert not result.stderr
        return result.stdout

    assert b'"allow"' in decision(folder)
    assert not decision(outside.parent)
    assert not decision(str(folder) + "/../adr")
    assert not decision(plugin / ".git")
    assert not decision(plugin / ".dokimos")
    assert not decision(Path.home())
    assert not decision(folder, cwd=str(outside.parent))
    if tool == "Glob":
        assert not decision(folder, "../*.md")
    else:
        assert b'"allow"' in decision(folder / "guide.md", "target")
        assert not decision(folder, "target", glob="../*.md")
    unsafe = folder / "other.md"
    unsafe.symlink_to(outside)
    assert not decision(folder)
    unsafe.unlink()
    unsafe.hardlink_to(outside)
    assert not decision(folder)
    unsafe.unlink()
    put(folder / "clientKey.md")
    assert not decision(folder)


@pytest.mark.parametrize(
    ("roots", "path", "expected"),
    [
        *[
            (["."], f"project/src/{name}", "allow")
            for name in (
                "Panel.tsx",
                "index.html",
                "main.css",
                "theme.scss",
                "frame.json",
                "spec.md",
                "main.ts",
                "main.js",
                "App.jsx",
                "Orders.cs",
                "schema.graphql",
                "query.gql",
            )
        ],
        (["../api"], "api/Orders.cs", "allow"),
        (["{tmp}/api"], "api/deep/er/schema.graphql", "allow"),
        (["../api"], "project/src/Panel.tsx", ""),
        (["../api"], "api-other/Orders.cs", ""),
        ([], "project/src/Panel.tsx", ""),
        # A root that holds the settings folder never opens it.
        (["."], "project/.dokimos/config.toml", ""),
        (["."], "project/.dokimos/plans/a.ts", ""),
        (["."], "project/.DOKIMOS/a.ts", ""),
        ([".dokimos"], "project/.dokimos/plans/a.ts", ""),
        (["{home}/.local/share/dokimos"], "{home}/.local/share/dokimos/a.ts", ""),
        # Roots too wide to mean one repository.
        (["/"], "api/Orders.cs", ""),
        (["{home}"], "{home}/work/a.ts", ""),
        (["{home}/.."], "{home}/work/a.ts", ""),
        (["{home}/work"], "{home}/work/a.ts", "allow"),
        (["~/work"], "{home}/work/a.ts", "allow"),
        (["~"], "{home}/work/a.ts", ""),
        (["~/.config"], "{home}/.config/a.ts", ""),
        # Names, in any case, at any depth.
        *[
            (["."], f"project/src/{name}", "")
            for name in (
                ".env",
                ".env.ts",
                ".git/hook.js",
                "prod.env.ts",
                "environment.prod.ts",
                "Secrets.ts",
                "my-secret/a.ts",
                "CREDENTIALS.cs",
                "tokens.ts",
                "authToken.ts",
                "dbPassword.js",
                "passwd.js",
                "apiKey.ts",
                "KEYS.js",
                "keystore.js",
                "apiKeyConfig.ts",
                "apikeyconfig.ts",
                "APIKey.cs",
                "keyVault.ts",
                "signingKeyDev.cs",
                "EncryptionKeyProvider.cs",
                "keyPair.ts",
                "keypair.ts",
                "keyring.ts",
                "appEnv.ts",
                "envProd.ts",
                "dotenv.ts",
                "passphrase.ts",
                "id_rsa.ts",
                "passWord.cs",
                "passWd.ts",
                "passPhrase.ts",
                "passCode.ts",
                "SECRETs.ts",
                "TOKENs.ts",
                "APIKEYs.ts",
                "privkey.ts",
                "jwtkey.ts",
                "licensekey.ts",
                "clientkey.ts",
                "hostkey.ts",
                "prodkeys.ts",
                "privateData.ts",
                "id_rsa",
                "server.pem",
                "effects.allow",
                "effects.allow.ts",
                "appsettings.json",
                "AppSettings.Development.json",
                "local.settings.json",
                "launchSettings.json",
                "mySecrets.json",
                "credentials.json",
                "accessToken.json",
                "notes",
                "Panel.tsx.bak",
            )
        ],
        (["."], "project/src/Keyboard.tsx", "allow"),
        (["."], "project/src/AuthorList.tsx", "allow"),
        (["."], "project/src/keyCode.ts", "allow"),
        (["."], "project/src/onKeyDown.ts", "allow"),
        (["."], "project/src/monkey.ts", "allow"),
        (["."], "project/src/hotkeys.ts", "allow"),
        (["."], "project/src/Envelope.tsx", "allow"),
    ],
)
def test_only_source_files_in_configured_roots_are_readable(
    roots: list[str],
    path: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    names = {"tmp": tmp_path, "home": Path.home()}
    project = tmp_path / "project"
    configure(project, *(root.format(**names) for root in roots))
    target = tmp_path / path.format(**names)
    if not target.exists():
        put(target)
    assert read_decision(str(target), project, monkeypatch, capsys) == expected


def test_links_and_special_files_are_not_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project, src = tmp_path / "project", tmp_path / "project/src"
    configure(project, "src", "../linked", "../linked/deep")
    real, outside = put(src / "real.ts"), put(tmp_path / "outside/a.ts")
    env = put(src / ".env")
    put(tmp_path / "outside/deep/b.ts")
    (src / "out.ts").symlink_to(outside)
    (src / "outdir").symlink_to(outside.parent)
    (src / "env.link.ts").symlink_to(env)
    (src / "inner.ts").symlink_to(real)
    (src / "loop.ts").symlink_to(src / "loop.ts")
    (src / "hard.ts").hardlink_to(outside)
    (tmp_path / "in.ts").symlink_to(real)
    (tmp_path / "indir").symlink_to(src)
    (tmp_path / "linked").symlink_to(outside.parent)
    (src / "folder.ts").mkdir()
    os.mkfifo(src / "pipe.ts")
    refused = [
        *(src / n for n in ("out.ts", "outdir/a.ts", "env.link.ts", "inner.ts", "loop.ts", "hard.ts")),
        *(src / n for n in ("folder.ts", "pipe.ts", "gone.ts", "../src/real.ts", "../../outside/a.ts")),
        *(
            tmp_path / n
            for n in ("in.ts", "indir/real.ts", "linked/a.ts", "linked/deep/b.ts", "outside/deep/b.ts")
        ),
    ]
    for path in refused:
        assert read_decision(str(path), project, monkeypatch, capsys) == "", path
    assert read_decision("src/real.ts", project, monkeypatch, capsys) == ""
    assert read_decision(str(real), project, monkeypatch, capsys) == "allow"


@pytest.mark.parametrize(
    "settings",
    [
        b"[[repos]\nroot = '.'",
        b"\xff\xfe",
        b"repos = 3",
        b"repos = ['.']",
        b"repos = {root = '.'}",
        b"[[repos]]\nid = 'web'",
        b"[[repos]]\nroot = 1",
        b"[[repos]]\nroot = ''",
        b"[[repos]]\nroot = ' '",
        b'[[repos]]\nroot = "a\\u0000b"',
        b"x = " + b"[" * 9000,
        b"[[repos]]\nroot = '.'\n#" + b"x" * 65_536,
    ],
    ids=str,
)
def test_unusable_settings_open_no_source(
    settings: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = put(tmp_path / "src/a.ts")
    assert read_decision(str(source), tmp_path, monkeypatch, capsys) == ""
    configure(tmp_path, ".")
    config = tmp_path / ".dokimos/config.toml"
    config.write_bytes(settings)
    assert read_decision(str(source), tmp_path, monkeypatch, capsys) == ""


def test_settings_that_are_not_a_plain_file_open_no_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = put(tmp_path / "src/a.ts")
    configure(tmp_path, ".")
    config = tmp_path / ".dokimos/config.toml"
    assert read_decision(str(source), tmp_path, monkeypatch, capsys) == "allow"
    config.chmod(0)
    assert read_decision(str(source), tmp_path, monkeypatch, capsys) == ""
    config.chmod(0o600)
    second = tmp_path / "second.toml"
    second.hardlink_to(config)
    assert read_decision(str(source), tmp_path, monkeypatch, capsys) == ""
    second.unlink()
    config.rename(tmp_path / "moved.toml")
    config.symlink_to(tmp_path / "moved.toml")
    assert read_decision(str(source), tmp_path, monkeypatch, capsys) == ""
    config.unlink()
    os.mkfifo(config)
    assert read_decision(str(source), tmp_path, monkeypatch, capsys) == ""
    config.unlink()
    (tmp_path / ".dokimos").rename(tmp_path / "settings")
    configure(tmp_path / "elsewhere", ".")
    (tmp_path / ".dokimos").symlink_to(tmp_path / "elsewhere/.dokimos")
    assert read_decision(str(source), tmp_path, monkeypatch, capsys) == ""


@pytest.mark.parametrize("path", [None, 7, True, [], {}, ["/etc/hosts"], "", "/", "a\0b", "/\0.ts"])
def test_odd_read_inputs_are_not_allowed(
    path: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(tmp_path, ".")
    assert read_decision(path, tmp_path, monkeypatch, capsys) == ""


@pytest.mark.parametrize(
    ("tool", "key", "value"),
    [
        ("Edit", "file_path", "notes/config.toml"),
        ("Write", "file_path", "{root}/notes.toml"),
        ("Write", "file_path", "\ud800/../.dokimos/config.toml"),
        ("Bash", "command", "echo x > notes/config.toml"),
        ("Bash", "command", "cd notes && echo x > config.toml"),
        ("Bash", "command", "cp new.toml notes"),
        ("Bash", "command", "echo x > plans/../config.toml"),
        ("Bash", "command", "mkdir gone && echo x > gone/../notes/config.toml"),
        ("Edit", "file_path", "plans/../notes/config.toml"),
    ],
)
def test_changing_the_settings_through_a_link_asks(
    tool: str,
    key: str,
    value: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The settings decide which folders are readable, so a link must not hide a change to them.
    configure(tmp_path, ".")
    (tmp_path / "notes").symlink_to(tmp_path / ".dokimos")
    (tmp_path / "notes.toml").symlink_to(tmp_path / ".dokimos/config.toml")
    (tmp_path / ".dokimos/plans").mkdir()
    (tmp_path / "plans").symlink_to(tmp_path / ".dokimos/plans")
    monkeypatch.chdir(tmp_path)
    decide = runpy.run_path(str(HOOKS / "_rules.py"))["decide"]
    event = {"tool_name": tool, "tool_input": {key: value.format(root=tmp_path)}}
    assert decide(event, str(PLUGIN), str(tmp_path))[0] == "ask"


@pytest.mark.parametrize(
    "padding",
    [
        "cd x;" * 2000,
        "cd x; cd ..;" * 2000,
        "cd " + "x/" * 40_000 + ";",
        "cd " + "x/" * 2000 + ";touch " + "a " * 40_000 + ";",
        "touch " + "a " * 60_000 + ";",
        "touch loop;",
        "touch missing_loop;",
    ],
    ids=[
        "many cd",
        "back and forth",
        "long cd",
        "long cd and arguments",
        "many arguments",
        "link loop",
        "missing loop",
    ],
)
def test_a_command_past_the_path_limit_asks_and_still_denies(
    padding: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A hook that runs past its timeout blocks nothing, so unbounded path work would lose the deny.
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    (tmp_path / "missing_loop").symlink_to("gone/../missing_loop")
    for command, decision, reason in (
        ("git status", "ask", "too long"),
        ("rm -rf /", "deny", REMOVE),
        ("acli jira workitem delete KEY-1", "deny", JIRA),
    ):
        event = {"tool_name": "Bash", "tool_input": {"command": padding + command}}
        response = msgspec.json.decode(run_guard(event, tmp_path, monkeypatch, capsys))["hookSpecificOutput"]
        assert response["permissionDecision"] == decision
        assert reason in response["permissionDecisionReason"]


def test_too_many_configured_folders_open_no_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = put(tmp_path / "src/a.ts")
    configure(tmp_path, ".")
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    config = tmp_path / ".dokimos/config.toml"
    config.write_text("[[repos]]\nroot='loop'\n" + config.read_text())
    assert read_decision(str(source), tmp_path, monkeypatch, capsys) == ""


@pytest.mark.parametrize(
    "command",
    [
        "git add " + "src/features/orders/panels/File.tsx " * 1000,
        'gh pr create --body "' + "Changed src/orders/Panel.tsx and docs/a.md. " * 700 + '"',
        'gh pr create --body "' + "src/orders/Panel.tsx," * 1500 + '"',
        'git commit -m "' + "x" * 300 + "/a" * 15_000 + '"',
        'git commit -m "src/a.ts/' + "b/" * 15_000 + '"',
        'git commit -m "' + "gone/../b/" * 3000 + '"',
    ],
    ids=["files", "text", "no spaces", "long first name", "below a file", "parent folders"],
)
def test_a_long_ordinary_command_does_not_ask(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path / "src/a.ts")
    event = {"tool_name": "Bash", "tool_input": {"command": command}}
    assert not run_guard(event, tmp_path, monkeypatch, capsys)


@pytest.mark.parametrize("filler", ["x ", "(", "`", "'", '"a" ', "-", "\\"])
def test_a_long_gitlab_command_is_decided_in_time(
    filler: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    command = "glab release create v1 " + filler * 20_000
    start = time.perf_counter()
    out = run_guard({"tool_name": "Bash", "tool_input": {"command": command}}, tmp_path, monkeypatch, capsys)
    assert time.perf_counter() - start < 2.5
    assert msgspec.json.decode(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_raw_console_log_is_denied_across_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = put(tmp_path / ".dokimos/runs/trial/console-raw.jsonl")
    link = tmp_path / "notes.txt"
    link.symlink_to(raw)
    cases: list[dict[str, object]] = [
        {"tool_name": "Read", "tool_input": {"file_path": str(raw)}},
        {"tool_name": "Read", "tool_input": {"file_path": str(link)}},
        {"tool_name": "Edit", "tool_input": {"file_path": ".dokimos/runs/trial/console-raw.jsonl"}},
        {"tool_name": "Write", "tool_input": {"file_path": str(link)}},
        {"tool_name": "Grep", "tool_input": {"path": ".dokimos/runs", "pattern": "error"}},
        {"tool_name": "Grep", "tool_input": {"path": ".", "glob": "*console-raw*"}},
        {"tool_name": "Glob", "tool_input": {"path": ".dokimos/runs/trial", "pattern": "*.jsonl"}},
        {"tool_name": "Bash", "tool_input": {"command": "cat .dokimos/runs/trial/console-raw.jsonl"}},
        {"tool_name": "Bash", "tool_input": {"command": "cat notes.txt"}},
        {"tool_name": "Bash", "tool_input": {"command": "cat <notes.txt"}},
        {"tool_name": "Bash", "tool_input": {"command": "python3 -c \"open('console-raw.jsonl')\""}},
    ]
    for event in cases:
        out = run_guard(event, tmp_path, monkeypatch, capsys)
        decision = msgspec.json.decode(out)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny", event
        assert "console-raw.jsonl" in decision["permissionDecisionReason"]
    launcher = str(HOOKS.parent / "scripts/dokimos")
    data = str(tmp_path.parent / "dokimos-data")
    review = (
        f'"{launcher}" "{data}" "{tmp_path}" report trial '
        '--record \'{"reference":"checked console-raw.jsonl"}\''
    )
    allowed = msgspec.json.decode(
        run_guard({"tool_name": "Bash", "tool_input": {"command": review}}, tmp_path, monkeypatch, capsys)
    )["hookSpecificOutput"]
    assert allowed["permissionDecision"] == "allow"


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
def test_configured_search_requires_a_verified_tree(
    tool: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "project"
    configure(project, "../web")
    root = tmp_path / "web"
    source = put(root / "src/Panel.tsx")
    outside = put(tmp_path / "other/Panel.tsx")
    put(root / "docs/guide.md")
    put(root / "routes.json")
    put(root / "theme.scss")

    def decision(path: Path | str, **extra: str) -> str:
        args = {"path": str(path), "pattern": "**/*.tsx" if tool == "Glob" else "Panel", **extra}
        out = run_guard({"tool_name": tool, "tool_input": args}, project, monkeypatch, capsys)
        return msgspec.json.decode(out)["hookSpecificOutput"]["permissionDecision"] if out else ""

    assert decision(root) == "allow"
    (project / "alias").symlink_to(root / "src")
    configure(project, "alias/../../web")
    assert not decision(root)
    configure(project, "../web")
    config = project / ".dokimos/config.toml"
    config.chmod(0)
    assert not decision(root)
    config.chmod(0o600)
    root.chmod(0)
    assert not decision(root)
    root.chmod(0o700)
    assert decision(source.parent) == "allow"
    assert decision(source) == ("allow" if tool == "Grep" else "")
    assert not decision(outside.parent)
    assert not decision(root / "../other")
    assert not decision(str(root) + "//src")
    assert not decision(root, cwd=str(outside.parent))
    ambiguous = root / "src*"
    ambiguous.mkdir()
    assert not decision(ambiguous)
    ambiguous.rmdir()
    assert decision(root, pattern="console-raw") == "deny"
    for pattern in (
        "../*.tsx",
        str(outside.parent / "*"),
        "*.allow",
        ".env*",
        "**/appsettings*.json",
        "--files",
    ):
        assert not decision(root, **{"pattern" if tool == "Glob" else "glob": pattern})
    for name in (
        "appsettings.prod.json",
        "local.settings.json",
        "launchSettings.json",
        "secret.json",
        "Credential.md",
        "token.js",
        ".env",
        ".git/config",
        "grant.allow",
        "backup.zip",
        "console-raw.jsonl",
    ):
        item = put(root / "docs" / name)
        assert not decision(root), name
        assert decision(item) != "allow", name
        item.unlink()
        if "/" in name:
            item.parent.rmdir()
    special = root / "other.ts"
    special.symlink_to(outside)
    assert not decision(root)
    special.unlink()
    special.hardlink_to(outside)
    assert not decision(root)
    special.unlink()
    os.mkfifo(special)
    assert not decision(root)
    assert decision(source.parent) == "allow"


def test_configured_search_stops_at_the_entry_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(tmp_path, "web")
    root = tmp_path / "web"
    root.mkdir()
    for i in range(4097):
        (root / f"{i}.ts").touch()
    for tool in ("Grep", "Glob"):
        event = {"tool_name": tool, "tool_input": {"path": str(root), "pattern": "x"}}
        assert not run_guard(event, tmp_path, monkeypatch, capsys)
