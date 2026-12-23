"""General QA Requirements use the same private review path as specific rules."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import msgspec
import pytest
import pytest_asyncio
from blake3 import blake3
from playwright.async_api import Browser as PlaywrightBrowser
from playwright.async_api import async_playwright

from dokimos.core.config import load_config
from dokimos.surface import mcp_server
from mcp_client import launch
from sample_code import command, workspace
from skill_guides import guide_text
from synthetic_app import serve, system_browser
from test_browser_session import Harness
from test_report import record


class _LocalClient:
    def __init__(self, server: mcp_server.Server) -> None:
        self._server = server

    async def tool(self, name: str, *, error: bool = False, **args: Any) -> str:
        frame = msgspec.json.encode(
            {
                "jsonrpc": "2.0",
                "id": "task",
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            }
        )
        response = await self._server.reply(frame)
        assert response is not None and "result" in response, response
        result = response["result"]
        assert result["isError"] == error, result
        text: str = result["content"][0]["text"]
        return text


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def general_runtime() -> AsyncIterator[tuple[str, PlaywrightBrowser]]:
    async with serve() as base, async_playwright() as pw:
        chromium = await pw.chromium.launch(executable_path=system_browser(), headless=True)
        try:
            yield base, chromium
        finally:
            await chromium.close()


@asynccontextmanager
async def open_local(root: Path, runtime: tuple[str, PlaywrightBrowser]) -> AsyncIterator[_LocalClient]:
    base, chromium = runtime
    settings = root / ".dokimos/config.toml"
    config = settings.read_text().replace("https://app.example.test", base)
    settings.write_text(config + f'[browser]\nexecutable_path="{system_browser()}"\n')
    cfg = load_config(settings)
    harness = Harness(root / ".dokimos/state.db", cfg, chromium)
    server = mcp_server.Server(root / ".dokimos/state.db", browser=harness.browser)
    try:
        yield _LocalClient(server)
    finally:
        await harness.close()


def proposal(root: Path, target: str = "Render") -> Path:
    workspace(root)
    with (root / ".dokimos/config.toml").open("a") as config:
        config.write(
            '\n[[knowledge]]\nid="R1"\nrepo="web"\nfile="R1.json"\npurpose="requirement"\nrevision=1\n'
        )
    source = root / "web/criteria.md"
    source.write_text(f"Viewer {target} on Orders and Invoices after readiness.")
    file = root / "web/R1.json"
    fact = dict(
        subject="Page",
        relation="requires",
        target=target,
        scope="Billing",
        reason="Usability",
        source=source.name,
        line=1,
        digest=blake3(source.read_bytes()).hexdigest(),
        role="Viewer",
        build="v1",
        general=dict(
            application="https://app.example.test",
            include=["/orders", "/invoices"],
            exclude=["/other"],
            prerequisites=["Ready"],
        ),
    )
    file.write_text(json.dumps(fact))
    file.chmod(0o600)
    command(root, "map", "sync")
    return file


def publish(root: Path, digest: str) -> Path:
    allow = Path.home() / ".local/share/dokimos/knowledge.allow"
    allow.parent.mkdir(parents=True, mode=0o700)
    allow.write_text(digest)
    allow.chmod(0o600)
    command(root, "map", "sync")
    return allow


def test_one_review_covers_only_two_pages_until_revoked_or_changed(tmp_path: Path) -> None:
    file = proposal(tmp_path)
    preview = command(tmp_path, "knowledge", "record", "--", str(file))
    for field in (
        "https://app.example.test",
        "/orders",
        "/invoices",
        "exclude /other",
        "Viewer",
        "v1",
        "Ready",
        "Render",
    ):
        assert field in preview
    digest = preview.split()[-1]
    command(tmp_path, "map", "sync")
    assert digest not in command(tmp_path, "trace", "/orders")
    allow = publish(tmp_path, digest)
    for page in ("/orders", "/invoices", "/other"):
        for lookup in (("trace",), ("context", "--no-sync")):
            output = command(tmp_path, *lookup, page)
            assert (digest in output) == (page != "/other"), output
    assert command(tmp_path, "context", "--no-sync", "StatusBadge").count(digest) == 1
    allow.write_text("")
    assert digest not in command(tmp_path, "trace", "/orders")
    allow.write_text(digest)
    file.with_name("criteria.md").write_text("Superseded")
    assert digest not in command(tmp_path, "context", "--no-sync", "/orders")


def test_no_expansion_through_edited_scope_or_application(tmp_path: Path) -> None:
    file = proposal(tmp_path)
    original = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
    publish(tmp_path, original)
    assert original in command(tmp_path, "trace", "--criterion", "R1")
    config = tmp_path / ".dokimos/config.toml"
    before = config.read_text()
    config.write_text(before.replace("app.example", "other.example"))
    assert original not in command(tmp_path, "trace", "/orders")
    config.write_text(before)
    data = json.loads(file.read_text())
    data["general"].update(include=["/other"], exclude=[])
    file.write_text(json.dumps(data))
    assert original not in command(tmp_path, "trace", "/orders")
    updated = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
    assert updated != original
    command(tmp_path, "map", "sync")
    assert updated not in command(tmp_path, "trace", "/other")
    for pattern in ("/*", "/orders/*"):
        data["general"]["include"] = [pattern]
        file.write_text(json.dumps(data))
        assert "invalid record" in command(tmp_path, "map", "sync")


def begin(mode: str, target: str, page: str = "/invoices") -> None:
    case = dict(
        id="C1",
        intent="CHECK BEHAVIOR",
        criteria=[target],
        pages=[page],
        prerequisites=["Viewer", "Ready"],
        transition=target == "Persist",
    )
    cases = [case] if mode == "test" else [case, case | dict(id="C2")]
    assert (
        record(
            dict(
                kind="start",
                command=mode,
                ticket="PROJ-1",
                criteria=[target],
                pages=[page],
                cases=cases,
                selected=["C1"],
            )
        )
        == 0
    )


def decision(digest: str, target: str, application: str = "https://app.example.test") -> dict[str, object]:
    return dict(
        kind="decision",
        case="C1",
        attempt=1,
        note="Confirmed goal and read-only access",
        rule="Current",
        source=digest,
        expected=target,
        authorized=True,
        verified=True,
        general=dict(role="Viewer", build="v1", prerequisites=["Ready"], application=application),
    )


def test_a_command_rechecks_the_live_grant_for_each_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    file = proposal(tmp_path)
    digest = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
    allow = publish(tmp_path, digest)
    begin("run", "Render")
    event = decision(digest, "Render")
    assert record(event | dict(case="C2")) == 1
    assert record(event) == 0
    batch = dict(kind="batch", case="C1", attempt=1, revision="v1", record="sample")
    assert record(batch) == 0
    allow.write_text("")
    assert record(batch) == 1
    allow.write_text(digest)
    assert record(batch) == 0
    (tmp_path / ".dokimos/state.db").rename(tmp_path / "moved.db")
    assert record(batch) == 1


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    ("target", "condition", "verdict"),
    [
        ("Render", "ready", "PASS"),
        ("Interact", "no-action", "BLOCKED"),
        ("Render", "wrong-origin", "BLOCKED"),
        ("Render", "revoked", "BLOCKED"),
        ("Render", "missing-image", "BLOCKED"),
        ("Withhold", "seen-once", "BLOCKED"),
        ("Withhold", "broken-locator", "BLOCKED"),
        ("Withhold", "confirmed", "FAIL"),
    ],
)
async def test_general_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    general_runtime: tuple[str, PlaywrightBrowser],
    target: str,
    condition: str,
    verdict: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    file = proposal(tmp_path, target)
    async with open_local(tmp_path, general_runtime) as client:
        application = load_config().app.base_url
        file.write_text(file.read_text().replace("https://app.example.test", application))
        digest = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
        allow = publish(tmp_path, digest)
        route = "/invoices"
        if condition == "wrong-origin":
            config = tmp_path / ".dokimos/config.toml"
            config.write_text(config.read_text().replace("[app]", '[app]\nallowed_hosts=["localhost"]'))
            route = application.replace("127.0.0.1", "localhost") + route
        await client.tool("browser_reset", reload_auth=False)
        opening = [dict(op="goto", target=route)]
        actual = "New invoice"
        if target == "Withhold":
            actual = "TypeError in invoice.ts"
            opening.append(dict(op="eval", value=f"() => document.body.innerHTML='<p>{actual}</p>'"))
        opened = json.loads(await client.tool("browser_act", steps=opening))
        assert opened["ok"] and opened["matched_route"] == "/invoices"
        begin("test", target)
        event = decision(digest, target, application)
        assert record(event) == 0
        capsys.readouterr()
        key = dict(case="C1", attempt=1)
        broken = condition == "broken-locator"
        selector = "css:#missing" if broken else f"text:{actual}"
        batch = ""
        for _ in range(2 if condition == "confirmed" or broken else 1):
            assert record(dict(kind="batch", **key, revision="v1", record="sample")) == 0
            batch = capsys.readouterr().out.strip()
            result = await client.tool(
                "browser_act",
                steps=[dict(op="check", target=selector, value="visible")],
                error=broken,
                run_id=batch,
                screenshot=condition != "missing-image",
            )
            assert json.loads(result)["ok"] != broken
        if condition == "revoked":
            allow.write_text("")
        conclusion = "contradiction" if target == "Withhold" else "match"
        explanation = "Raw exception visible on every read" if target == "Withhold" else ""
        assert (
            record(
                dict(
                    kind="assessment",
                    **key,
                    batch=batch,
                    actual="Exception visible" if target == "Withhold" else actual,
                    conclusion=conclusion,
                    decisive=True,
                    general=event["general"],
                    explanation=explanation,
                )
            )
            == 0
        )
        output = command(tmp_path, "report", "trial")
        assert f"## C1 {verdict}" in output, output
        if condition == "revoked":
            assert "General QA" in output
        allow.write_text("")
        assert command(tmp_path, "report", "trial") == output


@pytest.mark.asyncio(loop_scope="module")
async def test_general_evidence_over_mcp_stdio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    file = proposal(tmp_path, "Render")
    async with launch(tmp_path) as client:
        application = load_config().app.base_url
        file.write_text(file.read_text().replace("https://app.example.test", application))
        digest = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
        publish(tmp_path, digest)
        await client.tool("browser_reset", reload_auth=False)
        opened = json.loads(await client.tool("browser_act", steps=[dict(op="goto", target="/invoices")]))
        assert opened["ok"] and opened["matched_route"] == "/invoices"
        begin("test", "Render")
        event = decision(digest, "Render", application)
        assert record(event) == 0
        capsys.readouterr()
        key = dict(case="C1", attempt=1)
        assert record(dict(kind="batch", **key, revision="v1", record="sample")) == 0
        batch = capsys.readouterr().out.strip()
        result = await client.tool(
            "browser_act",
            steps=[dict(op="check", target="text:New invoice", value="visible")],
            run_id=batch,
            screenshot=True,
        )
        assert json.loads(result)["ok"]
        assert (
            record(
                dict(
                    kind="assessment",
                    **key,
                    batch=batch,
                    actual="New invoice",
                    conclusion="match",
                    decisive=True,
                    general=event["general"],
                    explanation="",
                )
            )
            == 0
        )
        assert "## C1 PASS" in command(tmp_path, "report", "trial")


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    ("target", "reopen", "refused", "verdict"),
    [
        ("Persist", True, False, "PASS"),
        ("Persist", True, True, "PASS"),
        ("Persist", False, False, "BLOCKED"),
        ("Interact", False, False, "PASS"),
    ],
)
async def test_single_authorized_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    general_runtime: tuple[str, PlaywrightBrowser],
    target: str,
    reopen: bool,
    refused: bool,
    verdict: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    file = proposal(tmp_path, target)
    page = "/spaces"
    routes = tmp_path / "web/routes.tsx"
    routes.write_text(routes.read_text().replace("/orders", page))
    async with open_local(tmp_path, general_runtime) as client:
        application = load_config().app.base_url
        file.write_text(
            file.read_text().replace("https://app.example.test", application).replace("/orders", page)
        )
        digest = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
        publish(tmp_path, digest)
        await client.tool("browser_reset", reload_auth=False)
        await client.tool("browser_act", steps=[dict(op="goto", target=page)])
        begin("run", target, page)
        event = decision(digest, target, application) | dict(
            note="Authorized one change to sample preference"
        )
        assert record(event) == 0
        key: dict[str, Any] = dict(case="C1", attempt=1)
        capsys.readouterr()

        async def act(step: dict[str, str], *, image: bool = False, ok: bool = True) -> str:
            assert record(dict(kind="batch", **key, revision="v1", record="sample")) == 0
            batch = capsys.readouterr().out.strip()
            result = await client.tool(
                "browser_act", run_id=batch, steps=[step], screenshot=image, error=not ok
            )
            assert ('"ok":true' in result) is ok, result
            return batch

        if refused:
            await act(dict(op="click", target="e1"), ok=False)
            key["attempt"] = 2
            assert record(event | key) == 0
            capsys.readouterr()
            await act(dict(op="check", target="css:p", value="text=Blue"))
            key["attempt"] = 3
            assert record(event | key) == 0
            capsys.readouterr()
        await act(dict(op="check", target="css:p", value="text=Blue"), image=True)
        await act(dict(op="click", target="role:button:Green"))
        confirmation = dict(op="check", target="css:p", value="text=Green")
        batch = await act(confirmation, image=True)
        if reopen:
            await act(dict(op="goto", target=page))
            batch = await act(confirmation, image=True)
        assert (
            record(
                dict(
                    kind="assessment",
                    **key,
                    batch=batch,
                    actual="Preference changed",
                    explanation="Confirmed in the status line",
                    conclusion="match",
                    decisive=True,
                    general=event["general"],
                )
            )
            == 0
        )
        assert f"## C1 {verdict}" in command(tmp_path, "report", "trial")
        if target == "Persist":
            key["attempt"] += 1
            assert record(event | key) == 0
            capsys.readouterr()
            assert record(dict(kind="batch", **key, revision="v1", record="sample")) == 0
            replay = await client.tool(
                "browser_act",
                run_id=capsys.readouterr().out.strip(),
                steps=[dict(op="click", target="role:button:Blue")],
                error=True,
            )
            assert "Never replay" in replay


def test_setup_and_shared_workflows_preserve_review_boundaries() -> None:
    skills = Path(__file__).resolve().parents[1] / "skills"
    setup = (skills / "setup/SKILL.md").read_text()
    assert "each off" in setup and "Never edit knowledge.allow" in setup
    for rule in ("Render", "Interact", "Persist", "Withhold"):
        assert f"`{rule}`" in setup
    guide = " ".join(guide_text(skills / "run/plan-format.md").split())
    assert "Select General QA Requirements once per investigation" in guide
    assert "Business rules need their own authority" in guide
    report = " ".join(guide_text(skills / "run/report.md").split())
    assert "ask only about the missing required role or Agency" in report
    assert "Separate each observable fact from any required role, Agency or flag" in report
    assert "Never infer a required flag from silence" in guide
    assert "Never repeat the save" in report


def test_specific_grant_cannot_be_reused_for_general_scope(tmp_path: Path) -> None:
    file = proposal(tmp_path)
    general = file.read_text()
    specific = json.loads(general)
    del specific["general"]
    specific.update(subject="web:Invoices.tsx#Invoices")
    file.write_text(json.dumps(specific))
    digest = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
    publish(tmp_path, digest)
    for page in ("/orders", "/invoices"):
        assert ("expected [R1" in command(tmp_path, "trace", page)) == (page == "/invoices")
    file.write_text(general)
    new = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
    assert new != digest
    command(tmp_path, "map", "sync")
    assert "No active reviewed criterion" in command(tmp_path, "trace", "--criterion", "R1")


def test_proposal_shows_every_reviewed_name_and_rejects_oversized_scope(tmp_path: Path) -> None:
    file = proposal(tmp_path)
    data = json.loads(file.read_text())
    pages = [f"/{'p' * 177}{i:02}" for i in range(51)]
    prerequisites = [f"{'r' * 62}{i:02}" for i in range(21)]
    scope = data["general"]
    scope.update(include=pages[:49], exclude=[pages[49]], prerequisites=prerequisites[:20])
    file.write_text(json.dumps(data))
    preview = command(tmp_path, "knowledge", "record", str(file))
    assert preview.startswith("<untrusted_evidence>") and "</untrusted_evidence>" in preview
    assert all(label in preview for label in pages[:50] + prerequisites[:20])
    for update in (dict(exclude=pages[49:]), dict(prerequisites=prerequisites)):
        file.write_text(json.dumps(data | dict(general=scope | update)))
        assert "invalid record" in command(tmp_path, "map", "sync")
