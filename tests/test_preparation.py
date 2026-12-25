import asyncio
import re
from pathlib import Path

import pytest

from dokimos.browser.shared import Client, Request
from dokimos.core.files import personal_storage
from dokimos.core.models import Act
from dokimos.core.models import MacroStep as Step
from dokimos.surface import build_info
from dokimos.surface.cli import main
from report_helpers import record, start
from synthetic_app import snapshot_id_of
from test_browser_session import Harness, ref
from test_browser_session import browser as browser
from test_shared_browser import _NO_START, attached_owner
from test_shared_browser import _close_shared_browser as _close_shared_browser

LIVE = dict(
    route="/items/:id",
    account=["#account", "Sandbox"],
    agency=["#agency", "North"],
    role=["#role", "Manager"],
    ready=["h1", "Orders"],
    identity=[".order", "Sample"],
    state=[".state", "Draft"],
)
CHANGE = dict(
    record="sample", designation="user", button="Save", effects=["save"], after="Pending", cleanup="restore"
)
DECISION = dict(
    kind="decision",
    case="C0",
    attempt=1,
    rule="Preparation",
    note="No pending order",
    source="User designated Sample",
    authorized=True,
    verified=True,
    expected="Pending",
)
BATCH = dict(
    kind="batch", case="C0", attempt=1, revision="abc", record="sample", snapshot_id="s1", row="s1:e4"
)
STANDING = '\n[standing_approval]\nagency="North"\nrole="Manager"\nallow=["save"]\n'


def approve(effect: str, capsys: pytest.CaptureFixture[str]) -> Path:
    (digest,) = re.findall(effect + r" ([0-9a-f]{64})", capsys.readouterr().err)
    personal = personal_storage(create=True) / "effects.allow"
    personal.write_text(digest + "\n")
    personal.chmod(0o600)
    return personal


def test_standing_save_does_not_allow_sending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://staging.test/"\n' + STANDING)
    change = CHANGE | dict(effects=["save", "send"])
    assert record(start("run")) == 0
    assert record(DECISION | dict(live=LIVE | dict(prepare=change))) == 0
    assert record(BATCH) == 1
    approve("send", capsys)
    assert record(BATCH) == 0
    assert record(BATCH | dict(revision="other")) == 1
    assert record(start("run"), "other") == 0
    assert record(DECISION | dict(live=LIVE | dict(prepare=change)), "other") == 0
    assert record(BATCH, "other") == 1


async def orders(browser: Harness, extra: str = "", result: str = "Pending") -> dict[str, str]:
    config = Path(".dokimos/config.toml")
    if STANDING not in config.read_text():
        with config.open("a") as stream:
            stream.write(STANDING)
    await browser.reset(reload_auth=False)
    assert (await browser.act([Step("goto", "/items/1")])).ok
    await browser.page.set_content(f"""
        <span id="account">Sandbox</span><span id="agency">North</span>
        <span id="role">Manager</span><h1>Orders</h1>
        <table><tr><td class="order">Sample</td><td class="state" id="state">Draft</td>
        <td><button onclick="document.title+='S'; state.innerText='{result}'">Save</button>
        <button onclick="document.title+='R'; state.innerText='Draft'">Undo</button></td>
        </tr>{extra}</table>
    """)
    return await binding(browser)


async def binding(browser: Harness) -> dict[str, str]:
    tree = await browser.snapshot()
    return dict(snapshot_id=snapshot_id_of(tree), row=ref(tree, "row(?!group)"))


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("reason", ["existing", "different-button", "eligible"])
async def test_change_only_when_missing(
    browser: Harness, capsys: pytest.CaptureFixture[str], reason: str
) -> None:
    extra = '<tr><td class="order">Another</td><td class="state">Pending</td></tr>'
    scope = await orders(browser, extra if reason == "existing" else "")
    assert record(start("run"), reason) == 0
    assert record(DECISION | dict(live=LIVE | dict(prepare=CHANGE)), reason) == 0
    capsys.readouterr()
    assert record(BATCH | scope, reason) == 0
    token = capsys.readouterr().out.strip()
    button = "Undo" if reason == "different-button" else "Save"
    action = await browser.act([Step("click", "role:button:" + button, scope=scope["row"])], token)
    assert await browser.page.title() == ("S" if reason == "eligible" else "")
    assert action.ok == (reason == "eligible")
    assert main(argv=["report", reason]) == 0
    report = capsys.readouterr().out
    assert "## C0 BLOCKED" in report


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("on_leave", ["", "again"])
async def test_an_approved_change_runs_once_while_a_filter_has_the_focus(
    browser: Harness, capsys: pytest.CaptureFixture[str], on_leave: str
) -> None:
    await orders(browser, '<tr><td class="order">Other</td><td>Draft</td><td><button>Save</button></td></tr>')
    await browser.page.evaluate(
        """kind => {
        const filter = '<input aria-label="Filter" aria-autocomplete="list">';
        document.body.insertAdjacentHTML('afterbegin', filter);
        document.querySelector('input').onblur = () => {
            if (kind === 'again') document.querySelector('tr').append(document.createElement('td'));
        };
    }""",
        on_leave,
    )
    await browser.snapshot()
    run = "filtered-" + on_leave
    assert record(start("run"), run) == 0
    assert record(DECISION | dict(rule="Current", case="C1"), run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", case="C1", attempt=1, revision="abc", record="other"), run) == 0
    token = capsys.readouterr().out.strip()
    assert (await browser.act([Step("fill", "role:textbox:Filter", "Sample")], token)).ok
    scope = await binding(browser)
    assert record(DECISION | dict(live=LIVE | dict(prepare=CHANGE)), run) == 0
    capsys.readouterr()
    assert record(BATCH | scope, run) == 0
    token = capsys.readouterr().out.strip()
    action = await browser.act([Step("click", "role:button:Save", scope=scope["row"])], token)
    assert action.ok and await browser.page.title() == "S", action.error
    assert record(BATCH | scope, run) == 1


@pytest.mark.asyncio(loop_scope="module")
async def test_uncertain_save_locks_only_that_record(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    scope = await orders(browser, result="Draft")
    run = "unconfirmed"
    assert record(start("run"), run) == 0
    change = DECISION | dict(live=LIVE | dict(prepare=CHANGE))
    assert record(change, run) == 0
    capsys.readouterr()
    assert record(BATCH | scope, run) == 0
    token = capsys.readouterr().out.strip()
    action = await browser.act([Step("click", "role:button:Save", scope=scope["row"])], token)
    assert await browser.page.title() == "S"
    assert not action.ok
    assert record(change | dict(attempt=2), run) == 0
    assert record(BATCH | scope | dict(attempt=2), run) == 1
    assert record(DECISION | dict(rule="Current", case="C1", live=LIVE), run) == 0
    assert record(BATCH | scope | dict(case="C1"), run) == 1
    assert record(DECISION | dict(rule="Current", case="C1", attempt=2), run) == 0
    assert record(dict(kind="batch", case="C1", attempt=2, revision="abc", record="other"), run) == 0
    assert main(argv=["report", run]) == 0
    assert "Uncertain action on sample. Never replay." in capsys.readouterr().out


@pytest.mark.asyncio(loop_scope="module")
async def test_standing_approval_covers_same_run_restore(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    scope = await orders(browser)
    run = "standing-cleanup"
    assert record(start("run"), run) == 0
    assert record(DECISION | dict(live=LIVE | dict(prepare=CHANGE)), run) == 0
    capsys.readouterr()
    batch = BATCH | scope
    assert record(batch, run) == 0
    token = capsys.readouterr().out.strip()
    action = await browser.act([Step("click", "role:button:Save", scope=scope["row"])], token)
    assert action.ok
    assert record(batch, run) == 1
    assessment = dict(
        kind="assessment",
        case="C0",
        attempt=1,
        batch=token,
        conclusion="match",
        actual="Pending",
        decisive=True,
    )
    assert record(assessment, run) == 1
    assert main(argv=["report", run]) == 0
    assert "Outstanding cleanup for sample" in capsys.readouterr().out
    scope = await binding(browser)
    cleanup = CHANGE | dict(button="Undo", after="Draft", cleanup="none", restore=token)
    live = LIVE | dict(prepare=cleanup, state=[".state", "Pending"])
    assert record(DECISION | dict(attempt=2, expected="Draft", live=live), run) == 0
    batch = BATCH | scope | dict(attempt=2)
    capsys.readouterr()
    assert record(batch, run) == 0
    cleanup_token = capsys.readouterr().out.strip()
    action = await browser.act([Step("click", "role:button:Undo", scope=scope["row"])], cleanup_token)
    assert action.ok
    assert await browser.page.title() == "SR"
    assert record(batch, run) == 1
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert "Outstanding cleanup" not in report and "Verified cleanup for sample" in report


@pytest.mark.asyncio(loop_scope="module")
async def test_revoking_standing_approval_blocks_restore_at_dispatch(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    scope = await orders(browser)
    run = "revoked-restore"
    assert record(start("run"), run) == 0
    assert record(DECISION | dict(live=LIVE | dict(prepare=CHANGE)), run) == 0
    capsys.readouterr()
    assert record(BATCH | scope, run) == 0
    token = capsys.readouterr().out.strip()
    assert (await browser.act([Step("click", "role:button:Save", scope=scope["row"])], token)).ok
    scope = await binding(browser)
    cleanup = CHANGE | dict(button="Undo", after="Draft", cleanup="none", restore=token)
    live = LIVE | dict(prepare=cleanup, state=[".state", "Pending"])
    assert record(DECISION | dict(attempt=2, expected="Draft", live=live), run) == 0
    capsys.readouterr()
    assert record(BATCH | scope | dict(attempt=2), run) == 0
    cleanup_token = capsys.readouterr().out.strip()
    config = Path(".dokimos/config.toml")
    saved = config.read_text()
    try:
        config.write_text(saved.replace(STANDING, ""))
        action = await browser.browser.execute(
            Act([Step("click", "role:button:Undo", scope=scope["row"])], cleanup_token)
        )
        assert "Never replay" in action.error and await browser.page.title() == "S"
    finally:
        config.write_text(saved)


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    ("initial_effects", "restore_effects", "needed"),
    [
        (["save"], ["save", "delete"], "delete"),
        (["save", "send"], ["save"], "save"),
    ],
)
async def test_separate_approved_cleanup_when_outside_standing(
    browser: Harness,
    capsys: pytest.CaptureFixture[str],
    initial_effects: list[str],
    restore_effects: list[str],
    needed: str,
) -> None:
    scope = await orders(browser)
    run = f"personal-cleanup-{needed}"
    assert record(start("run"), run) == 0
    initial = CHANGE | dict(effects=initial_effects)
    assert record(DECISION | dict(live=LIVE | dict(prepare=initial)), run) == 0
    capsys.readouterr()
    batch = BATCH | scope
    if "send" in initial_effects:
        assert record(batch, run) == 1
        approve("send", capsys)
    assert record(batch, run) == 0
    token = capsys.readouterr().out.strip()
    assert (await browser.act([Step("click", "role:button:Save", scope=scope["row"])], token)).ok
    scope = await binding(browser)
    cleanup = CHANGE | dict(
        button="Undo", after="Draft", cleanup="none", restore=token, effects=restore_effects
    )
    live = LIVE | dict(prepare=cleanup, state=[".state", "Pending"])
    assert record(DECISION | dict(attempt=2, expected="Draft", live=live), run) == 0
    batch = BATCH | scope | dict(attempt=2)
    capsys.readouterr()
    assert record(batch, run) == 1
    approve(needed, capsys)
    assert record(batch, run) == 0
    cleanup_token = capsys.readouterr().out.strip()
    assert (await browser.act([Step("click", "role:button:Undo", scope=scope["row"])], cleanup_token)).ok
    assert await browser.page.title() == "SR"


@pytest.mark.asyncio(loop_scope="module")
async def test_shared_owner_has_no_standing_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    async with attached_owner(STANDING) as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            visit = await client.call(Request.tool(Act([Step("goto", "/items/1")])))
            assert visit.result and visit.result.ok
            assert record(start("run")) == 0
            assert record(DECISION | dict(live=LIVE | dict(prepare=CHANGE))) == 0
            assert record(BATCH) == 1
            approve("save", capsys)
            assert record(BATCH | dict(snapshot_id="s2", row="s2:e4")) == 1
            assert "save " in capsys.readouterr().err
            assert record(BATCH) == 0
            assert session.page.url.endswith("/items/1")
        finally:
            client.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_revocation_at_dispatch_prevents_every_effect(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    scope = await orders(browser)
    run = "revoked"
    assert record(start("run"), run) == 0
    change = CHANGE | dict(effects=["save", "send"])
    assert record(DECISION | dict(live=LIVE | dict(prepare=change)), run) == 0
    assert record(BATCH | scope, run) == 1
    personal = approve("send", capsys)
    assert record(BATCH | scope, run) == 0
    token = capsys.readouterr().out.strip()
    personal.write_text("")
    action = await browser.browser.execute(
        Act([Step("click", "role:button:Save", scope=scope["row"])], token)
    )
    assert "Never replay" in action.error and await browser.page.title() == ""


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("when", ["before", "after"])
async def test_interrupted_preparation_stays_locked_after_reset(
    browser: Harness, capsys: pytest.CaptureFixture[str], when: str
) -> None:
    scope = await orders(browser)
    run = "interrupted-" + when
    assert record(start("run"), run) == 0
    assert record(DECISION | dict(live=LIVE | dict(prepare=CHANGE)), run) == 0
    capsys.readouterr()
    assert record(BATCH | scope, run) == 0
    token = capsys.readouterr().out.strip()
    steps = [Step("click", "role:button:Save", scope=scope["row"])]
    if when == "before":
        await browser.page.close()
        assert not (await browser.act(steps, token)).ok
    else:
        await browser.page.evaluate("""document.querySelector('button').addEventListener(
            'click', () => void fetch('/never'))""")
        async with browser.page.expect_request("**/never", timeout=2500):
            task = asyncio.create_task(browser.act(steps, token))
        assert await browser.page.title() == "S"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await browser.reset(reload_auth=False)
    assert record(BATCH | scope, run) == 1
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    if when == "before":
        assert '"completed":0' in report and '"category":"safety"' in report
        assert "Outstanding cleanup" not in report
    else:
        assert "Uncertain action on sample" in report
        assert "Outstanding cleanup for sample" in report


def test_preparation_rejects_untrusted_or_mismatched_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://staging.test/"\n' + STANDING)
    assert record(start("run")) == 0
    for bad in (
        dict(designation="plan"),
        dict(effects=list[str]()),
        dict(record="secret123"),
        dict(after="Draft"),
    ):
        assert record(DECISION | dict(live=LIVE | dict(prepare=CHANGE | bad))) == 1
    untrimmed = LIVE | dict(prepare=CHANGE | dict(after="Pending "))
    assert record(DECISION | dict(expected="Pending ", live=untrimmed)) == 1
    assert record(DECISION | dict(rule="Current", live=LIVE | dict(prepare=CHANGE))) == 1
    assert record(DECISION | dict(live=LIVE | dict(prepare=CHANGE))) == 0
    assert record(BATCH | dict(record="different")) == 1
    assert record(BATCH | dict(grants={"save": "standing"})) == 1
    assert record(BATCH | dict(revision="pending")) == 1
    setting = CHANGE | dict(effects=["save", "delete"], designation="rule", after="Disabled")
    live = LIVE | dict(prepare=setting, state=[".alerts", "Enabled"])
    assert record(DECISION | dict(attempt=2, live=live, expected="Disabled")) == 0
    capsys.readouterr()
    assert record(BATCH | dict(attempt=2)) == 1
    error = capsys.readouterr().err
    assert "delete " in error and "save " not in error
    for attempt, role in ((3, "Viewer"), (4, "Manager")):
        agency = "North" if role == "Viewer" else "South"
        stale = LIVE | dict(role=["#role", role], agency=["#agency", agency], prepare=CHANGE)
        assert record(DECISION | dict(attempt=attempt, live=stale)) == 0
        assert record(BATCH | dict(attempt=attempt)) == 1
        assert "save " in capsys.readouterr().err
