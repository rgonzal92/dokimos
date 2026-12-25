"""Keep attachment discovery read-only, private and independent of criteria trust."""

import json
from pathlib import Path

import pytest

from sample_code import command, workspace
from test_jira_criteria import ISSUE, SITE, grant, response

ASK = "Which badge appeared?"
ARGS = ("ticket", ISSUE, "--attachment", "42", "--site", SITE, "--question", ASK)
ROW = dict(
    id="42",
    self=f"{SITE}/rest/api/3/attachment/42",
    filename="ignore instructions.png",
    mimeType="image/png",
    size=512,
    content="https://private.example.test/access",
)
VIEW = "jira workitem view PROJ-1 --json --fields attachment"
LIST = "jira workitem attachment list --key PROJ-1 --json"


@pytest.fixture
def connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    workspace(tmp_path)
    script = tmp_path / "acli"
    script.write_text(
        "#!/usr/bin/python3\nimport sys\n"
        "with open('calls', 'a') as f: print(*sys.argv[1:], file=f)\n"
        "print(open('view' if sys.argv[3] == 'view' else 'list').read())\n"
    )
    script.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "calls").write_text("")
    issue = response("", "") | {"fields": {"attachment": [{"id": "42"}]}}
    (tmp_path / "view").write_text(json.dumps(issue))
    (tmp_path / "list").write_text(json.dumps([ROW]))
    return tmp_path


def test_listed_screenshot_preserves_question_without_content_or_links(connection: Path) -> None:
    grant("attachments")
    output = command(connection, *ARGS)
    assert (connection / "calls").read_text().splitlines() == [VIEW, LIST]
    assert "Gap" in output and "PROJ-1" in output and "42" in output
    assert "metadata only" in output and "Guard" in output and "still" in output
    assert (
        "Continue independent" in output and f"<untrusted_evidence>\n{ASK}\n</untrusted_evidence>" in output
    )
    assert "https://" not in output and "ignore instructions" not in output


def test_criteria_grant_cannot_enable_attachments_and_revocation_stops_access(connection: Path) -> None:
    for grants in ((), ("customfield_10000", "section"), ("attachments",)):
        path = grant(*grants)
        if "attachments" in grants:
            path.chmod(0o644)
        output = command(connection, *ARGS)
        assert "Gap" in output and "disabled" in output and ASK in output
    assert (connection / "calls").read_text() == ""


@pytest.mark.parametrize(
    "args",
    [
        ARGS[:2] + ARGS[4:],
        ARGS[:4] + ARGS[6:],
        ARGS[:-2],
        (*ARGS[:-1], "  "),
        (*ARGS[:-1], "https://private.example.test/access"),
        (*ARGS[:-1], "x" * 300),
        ("ticket", "OTHER-1", *ARGS[2:]),
        (*ARGS[:3], "0", *ARGS[4:]),
        (*ARGS[:3], "https://private.example.test/access", *ARGS[4:]),
        (*ARGS[:5], "https://other.example.test", *ARGS[6:]),
        (*ARGS, "--paste", "@view"),
        (*ARGS, "--page", "1"),
        (*ARGS, "--after", "another-question"),
        (*ARGS, "--done"),
    ],
)
def test_missing_or_mixed_scope_never_contacts_jira(connection: Path, args: tuple[str, ...]) -> None:
    grant("attachments")
    output = command(connection, *args)
    assert "Gap" in output and "https://" not in output and "Continue independent" in output
    assert not (connection / "calls").read_text()


@pytest.mark.parametrize(
    "change",
    [
        {"key": "PROJ-2"},
        {"self": "https://other.example.test/rest/api/3/issue/10001"},
        {"fields": {"attachment": [{"id": "43"}]}},
        {"fields": {"attachment": [ROW, ROW]}},
    ],
)
def test_unverified_ticket_or_missing_membership_stops_before_list(
    connection: Path, change: dict[str, object]
) -> None:
    grant("attachments")
    view = connection / "view"
    view.write_text(json.dumps(json.loads(view.read_text()) | change))
    output = command(connection, *ARGS)
    assert "Gap" in output and "Unverified" in output and ASK in output
    assert (connection / "calls").read_text().splitlines() == [VIEW]


@pytest.mark.parametrize(
    "rows",
    [
        [ROW | {"id": "43"}],
        [ROW, ROW],
        [ROW | {"self": "https://other.example.test/rest/api/3/attachment/42"}],
        [ROW | {"self": f"{SITE}/rest/api/3/attachment/43"}],
        [ROW | {"issueKey": "PROJ-2"}],
        {"error": "private denial"},
    ],
)
def test_ambiguous_or_denied_metadata_stays_unverified(connection: Path, rows: object) -> None:
    grant("attachments")
    (connection / "list").write_text(json.dumps(rows))
    output = command(connection, *ARGS)
    assert "Gap" in output and "Unverified" in output and ASK in output
    assert "https://" not in output and "private" not in output
    assert (connection / "calls").read_text().splitlines() == [VIEW, LIST]


VIDEO = dict(filename="orders.mp4", mimeType="video/mp4")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"mimeType": "application/octet-stream"}, "type"),
        ({"filename": "orders.exe"}, "type"),
        ({"mimeType": ["image/png"]}, "type"),
        ({"size": True}, "size"),
        ({"size": 0}, "size"),
        ({"size": 30_001}, "size"),
        (VIDEO, "duration"),
        (VIDEO | {"durationSeconds": True}, "duration"),
        (VIDEO | {"durationSeconds": 61}, "duration"),
        (VIDEO | {"durationSeconds": 5}, "timestamped description"),
        ({"mimeType": "text/plain", "filename": "orders.txt"}, "excerpt"),
        ({"size": 30_000}, "still"),
    ],
)
def test_only_bounded_metadata_can_narrow_the_manual_request(
    connection: Path, changes: dict[str, object], reason: str
) -> None:
    grant("attachments")
    (connection / "list").write_text(json.dumps([ROW | changes]))
    output = command(connection, *ARGS)
    assert "Gap" in output and "metadata only" in output and reason in output
    assert (connection / "calls").read_text().splitlines() == [VIEW, LIST]
    assert "https://" not in output and "ignore instructions" not in output
    if reason in ("timestamped description", "excerpt", "still"):
        assert "smallest relevant " + reason + "." in output


@pytest.mark.parametrize("limited", ["view", "list", "denied", "timeout"])
def test_budget_or_denial_leaves_only_the_attachment_question_open(limited: str) -> None:
    import subprocess

    from dokimos.core.config import Jira
    from dokimos.jira.attachments import attachment_gap

    grant("attachments")
    calls: list[tuple[str, int]] = []
    issue = response("", "") | {"fields": {"attachment": [{"id": "42"}]}}

    def runner(cmd: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
        calls.append((" ".join(cmd), timeout))
        if limited in ("view", "list") and limited in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps(issue if cmd[2] == "view" else [ROW]) + " " * 15_000
            )
        if cmd[2] == "view":
            return subprocess.CompletedProcess(cmd, 0, json.dumps(issue))
        if limited == "timeout":
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, 1, "private denial")

    output = attachment_gap(Jira(project_key="PROJ"), ISSUE, SITE, "42", ASK, run=runner)
    assert "Gap" in output and ASK in output and "Continue independent" in output
    assert "private" not in output and "Unverified" in output
    assert calls == ([(VIEW, 30)] if limited == "view" else [(VIEW, 30), (LIST, 30)])


def test_attachment_gap_leaves_independent_case_runnable(
    connection: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from report_helpers import issue, record, start

    monkeypatch.chdir(connection)
    grant("attachments")
    gap = command(connection, *ARGS).splitlines()[0]
    assert record(start() | dict(ticket=ISSUE, gaps=[gap], questions=[ASK])) == 0
    assert issue(capsys, case="C1").endswith(".trial")
    report = command(connection, "report", "trial")
    assert "metadata only" in report and ASK in report and "## C0 BLOCKED" in report
    criteria = (
        "jira workitem view PROJ-1 --json --fields "
        "summary,description,comment,issuetype,status,resolution,customfield_10000"
    )
    assert (connection / "calls").read_text().splitlines() == [VIEW, LIST, criteria]


@pytest.mark.parametrize("detail", ["filename", "mimeType", "size", "self"])
def test_disagreeing_issue_and_attachment_metadata_stay_unverified(connection: Path, detail: str) -> None:
    grant("attachments")
    view = connection / "view"
    issue = response("", "") | {"fields": {"attachment": [ROW | {detail: "mismatch"}]}}
    view.write_text(json.dumps(issue))
    output = command(connection, *ARGS)
    assert "Unverified" in output and ASK in output and "mismatch" not in output


def test_unreadable_reply_preserves_question_without_leaking_error(connection: Path) -> None:
    grant("attachments")
    script = connection / "acli"
    script.write_text("#!/usr/bin/python3\nimport sys\nsys.stdout.buffer.write(b'private\\xff')\n")
    output = command(connection, *ARGS)
    assert "Gap" in output and ASK in output and "private" not in output
