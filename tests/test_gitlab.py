"""Read staging versions from GitLab through an injected or fake `glab`. No test contacts a server."""

import os
import subprocess
import time
import tomllib
from pathlib import Path
from urllib.parse import unquote

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.report import DEFAULT_ENV, DeploymentHistory, load_run
from dokimos.gitlab.client import fetch_versions
from dokimos.surface.cli import main
from recorded_checks import run_check
from sample_code import command, workspace

SITE = "https://app.example.test"
NOW = 1_797_782_400_000
SHA, OLD, MERGED = "a" * 40, "b" * 40, "c" * 40
WEB = 'id="web"\nhost="gitlab.example.test"\nproject="team/web"\nenvironment="staging"\n'
API = 'id="api"\nhost="gitlab.example.test"\nproject="team/sub/api"\nrelease_prefix="staging-"\n'


def settings(*targets: str) -> str:
    return f'[app]\nbase_url="{SITE}"\n' + "".join(f"[[gitlab.components]]\n{t}" for t in targets)


def config(*targets: str) -> WorkspaceConfig:
    return msgspec.convert(tomllib.loads(settings(*targets)), type=WorkspaceConfig)


def deployed(**changes: object) -> dict[str, object]:
    row = dict(id=7, sha=SHA, ref="main", status="success", environment={"name": "staging"})
    return row | {"deployable": {"tag": False, "commit": {"id": SHA, "title": "Fix total"}}} | changes


def merged(title: str = "ABC-12 Fix total", **changes: object) -> dict[str, object]:
    row = dict(title=title, source_branch="fix-total", state="merged", merge_commit_sha=MERGED)
    return row | changes


def release(tag: str = "staging-4", **changes: object) -> dict[str, object]:
    return dict(tag_name=tag, name=tag, description="", commit={"id": SHA, "title": "Tag"}) | changes


class Glab:
    """Answer by the end of the requested path, and keep each call."""

    def __init__(self, **replies: object) -> None:
        self.replies = replies
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
        assert 0 < timeout <= 20
        self.calls.append(args)
        endpoint = args[-1].partition("/")[2]
        reply = self.replies.get(
            endpoint, self.replies.get(endpoint.partition("?")[0].rpartition("/")[2], [])
        )
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return subprocess.CompletedProcess(args, reply, b"private host detail")
        return subprocess.CompletedProcess(
            args, 0, reply if isinstance(reply, bytes) else msgspec.json.encode(reply)
        )


def fetch(glab: Glab, *targets: str) -> DeploymentHistory:
    return fetch_versions(config(*targets or (WEB,)), run=glab, now_ms=lambda: NOW)


def test_two_components_are_read_with_get_requests_only() -> None:
    glab = Glab(deployments=[deployed()], merge_requests=[merged()], releases=[release()])
    found = fetch(glab, WEB, API)
    assert [(c.component, c.revision, c.source, c.environment, c.observed_ms) for c in found.components] == [
        ("web", SHA, "history", SITE, NOW),
        ("api", "staging-4", "history", SITE, NOW),
    ]
    assert not found.unrecorded
    assert all(call[:3] == ["api", "--hostname", "gitlab.example.test"] for call in glab.calls)
    paths = [unquote(call[3]) for call in glab.calls]
    assert all(len(call) == 4 for call in glab.calls)
    assert paths[0].startswith("projects/team/web/deployments?environment=staging&status=success&")
    assert "order_by=finished_at&sort=desc" in paths[0]
    assert paths[1].startswith("projects/team/web/deployments/7/merge_requests")
    assert paths[2].startswith("projects/team/sub/api/releases?")


@pytest.mark.parametrize("status", ["failed", "running", "canceled", "created", "blocked", "skipped"])
def test_only_a_successful_deployment_to_the_configured_environment_counts(status: str) -> None:
    rows = [deployed(sha=OLD, status=status), deployed(sha=OLD, environment={"name": "production"})]
    assert fetch(Glab(deployments=rows)).unrecorded == {"web": "No successful deployment found."}
    found = fetch(Glab(deployments=[*rows, deployed(), deployed(sha=OLD)]))
    assert [c.revision for c in found.components] == [SHA]


def test_only_a_published_release_of_the_track_counts() -> None:
    rows = [
        release("staging-9", upcoming_release=True),
        release("nightly-8"),
        release("staging-7"),
        release("staging-6"),
    ]
    assert [c.revision for c in fetch(Glab(releases=rows), API).components] == ["staging-7"]
    assert fetch(Glab(releases=rows[:2]), API).unrecorded == {"api": "No matching release found."}


def test_the_latest_matching_track_can_be_on_the_next_release_page() -> None:
    glab = Glab(releases=[release(f"nightly-{i}") for i in range(20)])
    glab.replies["team%2Fsub%2Fapi/releases?order_by=released_at&sort=desc&per_page=20&page=2"] = [
        release("staging-7", released_at="2099-01-01T00:00:00Z"),
        release("staging-6", released_at="2025-01-01T00:00:00Z"),
    ]
    assert [c.revision for c in fetch(glab, API).components] == ["staging-6"]


def test_a_tag_deployment_uses_the_tag_unless_its_name_is_unusable() -> None:
    def revision(ref: str) -> str:
        row = deployed(ref=ref, deployable={"tag": True, "commit": {"id": SHA, "title": "x"}})
        return fetch(Glab(deployments=[row])).components[0].revision

    assert revision("v1.4") == "v1.4"
    for name in ("v1 $(touch x)", "-v1", "x" * 65, "unknown", "release/4"):
        assert revision(name) == SHA


@pytest.mark.parametrize(
    ("merge", "linked"),
    [
        (merged(), {"ABC-12", MERGED}),
        (merged("ABC-123 Fix total"), {"ABC-123", MERGED}),
        (merged("ABC-12\u200b3 Fix total"), {"ABC-123", MERGED}),
        (merged("XABC-12 and ABC-12a"), {"XABC-12", MERGED}),
        (merged("Fix", source_branch="feature/ABC-12-total"), {"ABC-12", MERGED}),
        (merged("Fix", description="Follow-up to ABC-12"), {MERGED}),
        (merged(state="opened"), set[str]()),
        (merged(merge_commit_sha=None, squash_commit_sha=OLD), {"ABC-12", OLD}),
        (merged(merge_commit_sha="$(touch x)"), {"ABC-12"}),
    ],
)
def test_links_are_whole_tokens_from_the_deployed_work(merge: dict[str, object], linked: set[str]) -> None:
    (web,) = fetch(Glab(deployments=[deployed()], merge_requests=[merge])).components
    assert set(web.links) == {SHA} | linked


def test_a_revert_or_unread_list_of_merge_requests_links_nothing() -> None:
    fixes = [merged(), merged('Revert "Fix total"')]
    for reply in (fixes, [merged()] * 100, 1, b"{", subprocess.TimeoutExpired("glab", 1)):
        found = fetch(Glab(deployments=[deployed()], merge_requests=reply))
        assert [(c.revision, c.links) for c in found.components] == [(SHA, ())]
        assert found.notes["web"] and not found.unrecorded


@pytest.mark.parametrize(
    ("description", "linked"),
    [
        ("## Changes\r\n- Fix total (ABC-12)\r\n- [XYZ-3] Sort", {"ABC-12", "XYZ-3"}),
        ("- [x] ~~**ABC-12**~~ replaced by XYZ-3", {"XYZ-3"}),
        ("- [x] XYZ-3\n  * [ ] **ABC-12**", {"XYZ-3"}),
        ("- [ ] Remaining work\n  - ABC-12 Fix total\n- [x] XYZ-3", {"XYZ-3"}),
        ("1. [ ] Fix total\r\n   ABC-12\r\n2. [X] XYZ-3", {"XYZ-3"}),
        ("<!--\n- [x] ABC-12 Fix total\n-->\n- [x] XYZ-3", {"XYZ-3"}),
        ("- [ ] ABC-12 follow-up\n- [x] ABC-12 Fix total", {"ABC-12"}),
        ("ABC-12 fixed", {"ABC-12"}),
        ("ABC-12 fixed deferred loading", {"ABC-12"}),
        ("ABC-12 deferred", set[str]()),
        ("ABC-12 (deferred)", set[str]()),
        ("ABC-12 [deferred]", set[str]()),
        ("ABC-12 **deferred**", set[str]()),
        ("**ABC-12**: **deferred** to next release", set[str]()),
        ("ABC-12 deferred to v2", set[str]()),
        ("ABC-12 deferred for now", set[str]()),
        ("ABC-12 deferred for this release", set[str]()),
        ("ABC-12 hasn’t shipped", set[str]()),
        ("ABC-12 hasn't yet shipped", set[str]()),
        ("ABC-12 has not been shipped", set[str]()),
        ("ABC-12 has not yet been shipped", set[str]()),
        ("- ABC-12 Fix total\n- Rolled back XYZ-3", set[str]()),
        ("Known issues:\n- ABC-12 still wrong", set[str]()),
        (None, set[str]()),
    ],
)
def test_release_notes_link_their_tickets(description: str | None, linked: set[str]) -> None:
    (api,) = fetch(Glab(releases=[release(description=description)]), API).components
    assert set(api.links) == (linked | {SHA} if linked or description is None else linked)


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (1, "GitLab request failed. Check the connection, project and sign-in."),
        (subprocess.TimeoutExpired("glab", 1), "GitLab did not answer in time."),
        (FileNotFoundError(), "glab is missing."),
        (PermissionError(), "Cannot run glab."),
        (b"<html>", "GitLab sent an unexpected answer."),
        ({"message": "401 private"}, "GitLab sent an unexpected answer."),
        (b" " * (4 * 1024 * 1024 + 1), "GitLab sent too much data."),
        ([deployed(sha="$(x)")], "GitLab named no usable version."),
    ],
)
def test_an_unreadable_component_keeps_the_other_one(reply: object, reason: str) -> None:
    found = fetch(Glab(deployments=reply, releases=[release()]), WEB, API)
    assert found.unrecorded == {"web": reason}
    assert [c.component for c in found.components] == ["api"]


def test_a_slow_component_leaves_time_for_the_next_one() -> None:
    at = 0.0
    seen = []

    def slow(args: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
        nonlocal at
        seen.append(timeout)
        at += timeout
        raise subprocess.TimeoutExpired("glab", timeout)

    found = fetch_versions(config(WEB, API), run=slow, clock=lambda: at)
    assert seen == [10.0, 10.0] and set(found.unrecorded) == {"web", "api"}


def install(folder: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    fake = folder / "glab"
    fake.write_text("#!/bin/sh\n" + script)
    fake.chmod(0o700)
    monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.environ["PATH"])


def test_the_installed_program_gets_plain_arguments_outside_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = tmp_path / "calls"
    install(tmp_path, monkeypatch, f'pwd >> "{calls}"\nprintf "%s\\n" "$@" >> "{calls}"\necho "[]"\n')
    target = WEB.replace('"staging"', '"review/$(touch x) &a=b"')
    assert fetch_versions(config(target)).unrecorded == {"web": "No successful deployment found."}
    lines = calls.read_text().splitlines()
    assert lines[:4] == ["/", "api", "--hostname", "gitlab.example.test"] and len(lines) == 5
    assert "environment=review%2F%24%28touch%20x%29%20%26a%3Db&status=success" in lines[4]


def test_gitlab_uses_saved_sign_in_without_forwarding_ambient_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_names = ("GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN", "CI_JOB_TOKEN")
    for name in token_names:
        monkeypatch.setenv(name, "synthetic")
    unset = " && ".join('test -z "${' + name + '+x}"' for name in token_names)
    install(tmp_path, monkeypatch, 'test "$GLAB_ENABLE_CI_AUTOLOGIN" = false && ' + unset + ' && echo "[]"')
    assert fetch_versions(config(WEB)).unrecorded == {"web": "No successful deployment found."}


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        ("sleep 30 &\nexit 0\n", "GitLab did not answer in time."),
        ("sleep 30 & sleep 30\n", "GitLab did not answer in time."),
        ("exec cat /dev/zero\n", "GitLab sent too much data."),
        ("echo 'token glpat-private' >&2\nexit 1\n", "GitLab request failed."),
    ],
)
def test_a_stuck_flooding_or_failing_program_is_stopped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    script: str,
    reason: str,
) -> None:
    install(tmp_path, monkeypatch, script)
    quick = settings(WEB).replace("[[gitlab", "[gitlab]\ntimeout_seconds=1\n[[gitlab", 1)
    start = time.monotonic()
    found = fetch_versions(msgspec.convert(tomllib.loads(quick), type=WorkspaceConfig))
    assert time.monotonic() - start < 10
    assert found.unrecorded["web"].startswith(reason)
    assert "glpat" not in "".join(capfd.readouterr())


def serve_versions(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer for one deployed and one released component from saved files."""
    (root / "deployments").write_bytes(msgspec.json.encode([deployed()]))
    (root / "merges").write_bytes(msgspec.json.encode([merged()]))
    (root / "releases").write_bytes(msgspec.json.encode([release()]))
    choose = f'cd "{root}"\ncase "$4" in *merge_requests*) cat merges;; *deployments*) cat deployments;; '
    install(root, monkeypatch, choose + "*) cat releases;; esac\n")
    with (root / ".dokimos/config.toml").open("a") as stream:
        stream.write("".join(f"[[gitlab.components]]\n{target}" for target in (WEB, API)))


def test_a_recorded_failure_keeps_every_version_in_its_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    workspace(tmp_path)
    serve_versions(tmp_path, monkeypatch)
    command(tmp_path, "map", "sync")

    def record(**entry: object) -> str:
        return command(tmp_path, "report", "hunt", "--record", msgspec.json.encode(entry).decode())

    key = dict(case="C1", attempt=1)
    case = dict(id="C1", intent="CHECK BEHAVIOR", criteria=["Tax"], pages=["/orders"], prerequisites=[])
    scope = dict(ticket="", criteria=["Tax"], pages=["/orders"], cases=[case], selected=["C1"])
    opening = msgspec.json.encode(dict(kind="start", command="bug-hunt", **scope)).decode()
    assert main(argv=["report", "hunt", "--record", opening]) == 0
    output = capsys.readouterr()
    stamp = load_run("hunt", env=DEFAULT_ENV).start.started_ms
    assert output.out == f"Recorded start for hunt (1 selected case, entry 1, started_ms {stamp}).\n"
    assert output.err.startswith("<untrusted_evidence>") and "ABC-12" in output.err
    assert "api staging-4" in output.err
    ready = dict(authorized=True, verified=True, conditions="Viewer", checkpoint="Tax cell")
    record(kind="decision", **key, note="Open", rule="Current", expected="Tax", source="User", **ready)
    token = record(kind="batch", **key, revision=SHA, record="item1").strip()
    run_check(token, "C1", "/orders", DEFAULT_ENV)
    claim = dict(actual="Blank", conclusion="contradiction", decisive=True)
    record(kind="assessment", **key, batch=token, **claim)
    place = ("--route", "/orders", "--title", "Tax", "--symptom", "Blank")
    finding = command(tmp_path, "finding", "add", *place, "--batch", token, "--trigger", "Open").strip()
    detail = command(tmp_path, "finding", "show", finding)
    assert f"Versions web {SHA} (history) · api staging-4 (history)" in detail


def test_a_plan_start_records_the_fetched_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    workspace(tmp_path)
    serve_versions(tmp_path, monkeypatch)
    command(tmp_path, "map", "sync")
    command(tmp_path, "plans", "seed", "/orders", "--name", "tax")
    case = dict(id="C1", obligation_ids=["A1"], status="PLANNED", intent="CHECK BEHAVIOR", priority="P1")
    case |= dict(source="User", pages=["/orders"], steps="Open", expected="Tax", prerequisites=[], proof="x")
    claims = [dict(id="A1", text="Tax", origin="ai")]
    rest = [dict(disposition="uncovered", reason="Outside")]
    update = dict(obligations=claims, cases=[case], rest=rest, final=True)
    command(tmp_path, "plans", "save", "tax", "--record", msgspec.json.encode(update).decode())
    assert "api staging-4" in command(tmp_path, "plans", "start", "tax", "--run", "one")
    assert [c.component for c in load_run("one").start.versions] == ["web", "api"]


def test_doctor_checks_glab_only_for_configured_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    workspace(tmp_path)
    main(argv=["doctor"])
    assert "glab" not in capsys.readouterr().out
    serve_versions(tmp_path, monkeypatch)
    main(argv=["doctor"])
    assert "OK  glab for read-only GitLab versions of web, api" in capsys.readouterr().out
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    main(argv=["doctor"])
    assert "FAIL  glab for read-only GitLab versions of web, api" in capsys.readouterr().out


@pytest.mark.parametrize(
    "target",
    [
        WEB + 'token="glpat-private"\n',
        WEB.replace("gitlab.example.test", "user:pass@gitlab.example.test"),
        WEB.replace("gitlab.example.test", "https://gitlab.example.test"),
        WEB.replace("gitlab.example.test", "--help"),
        WEB.replace("team/web", "team/../web"),
        WEB.replace("team/web", "web"),
        WEB.replace("staging", ""),
        WEB.replace("staging", " "),
        WEB + 'release_prefix="v"\n',
        WEB.replace('"web"', '"unknown"'),
        WEB.replace('"web"', '"my token"'),
        WEB + "[[gitlab.components]]\n" + WEB,
    ],
)
def test_unsafe_targets_are_refused_without_repeating_them(tmp_path: Path, target: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(settings(target))
    with pytest.raises(SettingsError, match="Check settings in gitlab") as refused:
        load_config(path)
    assert "pass" not in str(refused.value) and "glpat" not in str(refused.value)
