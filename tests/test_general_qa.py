"""General QA Requirements use the same private review path as specific rules."""

import json
from pathlib import Path

import pytest
from blake3 import blake3

from dokimos.core.config import load_config
from mcp_client import launch
from sample_code import command, workspace
from skill_guides import guide_text
from test_report import record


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


def begin(mode: str, target: str, page: str = "/invoices", *, intent: str = "CHECK BEHAVIOR") -> None:
    case = dict(
        id="C1",
        intent=intent,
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


@pytest.mark.parametrize("mode", ["test", "run", "bug-hunt"])
def test_scope_and_live_conditions_apply_only_to_selected_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.chdir(tmp_path)
    file = proposal(tmp_path)
    digest = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
    allow = publish(tmp_path, digest)
    begin(mode, "Render")
    event = decision(digest, "Render")
    if mode != "test":
        assert record(event | dict(case="C2")) == 1
    batch = dict(kind="batch", case="C1", revision="v1", record="sample")
    observed = dict(
        application="https://app.example.test", role="Viewer", build="v1", prerequisites=["Ready"]
    )
    changes: list[dict[str, object]] = [
        dict(role="Admin"),
        dict(build="v2"),
        dict(prerequisites=[]),
        dict(application="https://other.example.test"),
    ]
    for i, change in enumerate(changes, 1):
        assert record(event | dict(attempt=i, general=observed | change)) == 0
        assert record(batch | dict(attempt=i)) == 1
    assert record(event | dict(attempt=5, authorized=False)) == 0
    assert record(batch | dict(attempt=5)) == 1
    assert record(event | dict(attempt=6)) == 0
    assert record(batch | dict(attempt=6, revision="v2")) == 1
    assert record(batch | dict(attempt=6)) == 0
    allow.write_text("")
    assert record(batch | dict(attempt=6)) == 1
    output = command(tmp_path, "report", "trial")
    assert "General QA" in output and "## C1 BLOCKED" in output


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "condition", "verdict"),
    [
        ("Render", "ready", "PASS"),
        ("Interact", "no-action", "BLOCKED"),
        ("Render", "wrong-page", "BLOCKED"),
        ("Render", "wrong-origin", "BLOCKED"),
        ("Render", "revoked", "BLOCKED"),
        ("Render", "changed-role", "BLOCKED"),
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
    target: str,
    condition: str,
    verdict: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    file = proposal(tmp_path, target)
    async with launch(tmp_path) as client:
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
        begin("test", target, "/orders" if condition == "wrong-page" else "/invoices")
        event = decision(digest, target, application)
        assert record(event) == 0
        capsys.readouterr()
        key = dict(case="C1", attempt=1)
        broken = condition == "broken-locator"
        selector = "css:#missing" if broken else f"text:{actual}"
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
        observed = event["general"]
        if condition == "changed-role":
            observed = dict(role="Admin", build="v1", prerequisites=["Ready"], application=application)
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
                    general=observed,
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "reopen", "verdict"),
    [("Persist", True, "PASS"), ("Persist", False, "BLOCKED"), ("Interact", False, "PASS")],
)
async def test_single_authorized_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
    reopen: bool,
    verdict: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    file = proposal(tmp_path, target)
    page = "/spaces"
    routes = tmp_path / "web/routes.tsx"
    routes.write_text(routes.read_text().replace("/orders", page))
    async with launch(tmp_path) as client:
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
        key = dict(case="C1", attempt=1)
        capsys.readouterr()

        async def act(step: dict[str, str], *, image: bool = False) -> str:
            assert record(dict(kind="batch", **key, revision="v1", record="sample")) == 0
            batch = capsys.readouterr().out.strip()
            result = await client.tool("browser_act", run_id=batch, steps=[step], screenshot=image)
            assert json.loads(result)["ok"], result
            return batch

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
            assert record(event | dict(attempt=2)) == 0
            assert record(dict(kind="batch", case="C1", attempt=2, revision="v1", record="sample")) == 0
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


@pytest.mark.parametrize(
    ("criterion", "page", "intent"),
    [
        ("Render", "/other", "CHECK BEHAVIOR"),
        ("Price", "/invoices", "CHECK BEHAVIOR"),
        ("Render", "/invoices", "UNCONFIRMED"),
    ],
)
def test_scope_cannot_supply_other_pages_business_rules_or_goals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, criterion: str, page: str, intent: str
) -> None:
    monkeypatch.chdir(tmp_path)
    file = proposal(tmp_path)
    digest = command(tmp_path, "knowledge", "record", str(file)).split()[-1]
    publish(tmp_path, digest)
    begin("run", criterion, page, intent=intent)
    assert record(decision(digest, "Render")) == 0
    assert record(dict(kind="batch", case="C1", attempt=1, revision="v1", record="sample")) == 1
    assert "General QA Requirement unavailable" in command(tmp_path, "report", "trial")
