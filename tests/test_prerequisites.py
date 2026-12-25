from pathlib import Path

import pytest

from dokimos.core.models import Act
from dokimos.core.models import MacroStep as Step
from dokimos.surface.cli import main
from report_helpers import record, start
from synthetic_app import snapshot_id_of
from test_browser_session import Harness, frame_scopes, ref
from test_browser_session import browser as browser

pytestmark = pytest.mark.asyncio(loop_scope="module")

LIVE = dict(
    route="/items/:id",
    account=["#account", "Sandbox"],
    agency=["#agency", "North"],
    role=["#role", "Viewer"],
    ready=["h1", "Orders"],
    identity=[".order", "Sample"],
    state=[".state", "Pending"],
)
DECISION = dict(
    kind="decision",
    case="C0",
    attempt=1,
    note="Check Viewer in North on the pending row",
    rule="Current",
    verified=True,
    authorized=True,
    source="User",
    expected="Details visible",
)
BATCH = dict(kind="batch", case="C0", attempt=1, revision="abc", record="sample")
ROW = """<h1>Orders</h1>
    <table><tr><td class="order">Sample</td><td class="state">Pending</td>
    <td><button onclick="document.title='clicked'">Details</button></td></tr></table>"""
HEADER = '<span id="account">Sandbox</span><span id="agency">North</span><span id="role">Viewer</span>'


@pytest.mark.parametrize("agency", ["North", "South"])
async def test_existing_record_in_required_agency(
    browser: Harness, capsys: pytest.CaptureFixture[str], agency: str
) -> None:
    run = f"scope-{agency}"
    decision = DECISION | dict(live=LIVE)
    assert record(start("run", "/items/:id"), run) == 0
    assert record(decision, run) == 0
    await browser.reset(reload_auth=False)
    assert (await browser.act([Step("goto", "/items/1")])).ok
    await browser.page.set_content(f"""
        <header><span id="account">Sandbox</span><span id="agency">{agency}</span>
        <span id="role">Viewer</span></header>
        {ROW}
    """)
    tree = await browser.snapshot()
    row = ref(tree, "row(?!group)")
    capsys.readouterr()
    assert record(BATCH | dict(snapshot_id=snapshot_id_of(tree), row=row), run) == 0
    token = capsys.readouterr().out.strip()
    result = await browser.act(
        [Step("check", "role:button:Details", "visible", scope=row)], token, screenshot=True
    )
    if result.ok:
        assert (
            record(
                dict(
                    kind="assessment",
                    case="C0",
                    attempt=1,
                    batch=token,
                    actual="Visible",
                    conclusion="match",
                    decisive=True,
                ),
                run,
            )
            == 0
        )
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    if agency == "North":
        assert result.ok and "## C0 PASS" in report, result.error
    else:
        assert not result.ok and result.steps_completed == 0 and "## C0 BLOCKED" in report, result.error
        assert not result.screenshot_path and "safety" in report
        assert record(decision | dict(case="C1"), run) == 1


async def test_recheck_record_conditions_in_frame(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    await browser.reset(reload_auth=False)
    assert (await browser.act([Step("goto", "/items/1")])).ok
    await browser.page.set_content("""
        <span id="account">Sandbox</span><span id="agency">North</span><span id="role">Viewer</span>
        <iframe name="orders" src="/shell"></iframe><iframe name="wrong" src="/shell"></iframe>
    """)
    orders = browser.page.frame(name="orders")
    assert orders
    await orders.set_content(
        ROW
        + """
        <span id="flag">Enabled</span><span id="units">Metric</span>
        <span id="before">One</span><span id="after">Two</span><span id="audit">Changed</span>"""
    )
    tree = await browser.snapshot()
    row = ref(tree, "row(?!group)")
    frame, wrong = frame_scopes(tree)
    live = LIVE | dict(
        frame_origin=browser.cfg.app.base_url.rstrip("/"),
        flags=[["#flag", "Enabled"]],
        settings=[["#units", "Metric"]],
        comparison=[["#before", "One"], ["#after", "Two"], ["#audit", "Changed"]],
    )
    batch = BATCH | dict(snapshot_id=snapshot_id_of(tree), row=row, frame=frame)

    assert record(start("run"), "wrong-frame") == 0
    assert record(DECISION | dict(live=live), "wrong-frame") == 0
    assert record(batch | dict(frame=wrong), "wrong-frame") == 1

    async def try_case(name: str, change: str) -> bool:
        assert record(start("run"), name) == 0
        assert record(DECISION | dict(live=live), name) == 0
        capsys.readouterr()
        assert record(batch, name) == 0
        token = capsys.readouterr().out.strip()
        await orders.evaluate(change)
        check = await browser.act([Step("check", "role:button:Details", "visible", scope=row)], token)
        assert record(DECISION | dict(case="C1"), name) == 0
        return check.ok

    assert await try_case("eligible", "true")
    assert not await try_case("flag", "flag.hidden=true")
    assert not await try_case("setting", "flag.hidden=false; units.innerText='Imperial'")
    assert not await try_case("hidden", "units.innerText='Metric'; audit.hidden=true")
    assert not await try_case(
        "role", "audit.hidden=false; parent.document.querySelector('#role').innerText='Manager'"
    )
    assert not await try_case(
        "record",
        """parent.document.querySelector('#role').innerText='Viewer';
                                         document.querySelector('.state').innerText='Closed'""",
    )
    assert await orders.title() == ""


async def test_protected_record_admits_only_one_final_click(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    await browser.reset(reload_auth=False)
    assert (await browser.act([Step("goto", "/items/1")])).ok
    await browser.page.set_content(HEADER + ROW)
    tree = await browser.snapshot()
    row = ref(tree, "row(?!group)")
    read = Step("check", "css:.state", "text=Pending", scope=row)
    click = Step("click", "role:button:Details", scope=row)
    decision = DECISION | dict(live=LIVE)
    batch = BATCH | dict(snapshot_id=snapshot_id_of(tree), row=row)
    scope = start("run") | dict(
        cases=[
            dict(
                id=c,
                intent="CHECK BEHAVIOR",
                criteria=["AC1"],
                pages=["/items"],
                prerequisites=["Viewer"],
                protected=True,
            )
            for c in ("C0", "C1")
        ]
    )
    assert record(scope, "unprotected") == 0
    assert record(DECISION, "unprotected") == 0
    assert record(BATCH, "unprotected") == 1
    for index, steps in enumerate(
        (
            [Step("eval", value="document.title='clicked'")],
            [Step("goto", "/")],
            [Step("press", value="Enter")],
            [click, read],
            [click, click],
            [read, click],
        )
    ):
        run = f"final-{index}"
        assert record(scope, run) == 0
        assert record(decision, run) == 0
        capsys.readouterr()
        assert record(batch, run) == 0
        token = capsys.readouterr().out.strip()
        reply = await browser.browser.execute(Act(steps, run_id=token))
        if steps == [read, click]:
            assert reply.result and reply.result.ok and await browser.page.title() == "clicked"
        else:
            assert reply.error or reply.result and not reply.result.ok
            assert await browser.page.title() == ""


@pytest.mark.parametrize(
    "cause", ["history", "reset", "role", "late", "duplicate", "ambiguous", "login", "config"]
)
async def test_changes_between_request_and_click(
    browser: Harness, capsys: pytest.CaptureFixture[str], cause: str
) -> None:
    async def open_page() -> str:
        await browser.reset(reload_auth=False)
        assert (await browser.act([Step("goto", "/items/1")])).ok
        await browser.page.set_content(HEADER + ROW)
        if cause == "late":
            await browser.page.evaluate("document.querySelector('button').disabled=true")
        if cause == "duplicate":
            await browser.page.evaluate("""const row=document.querySelector('tr');
                row.parentElement.append(row.cloneNode(true))""")
        return await browser.snapshot()

    run = f"changed-{cause}"
    assert record(start("run"), run) == 0
    assert record(DECISION | dict(live=LIVE), run) == 0
    tree = await open_page()
    row = ref(tree, "row(?!group)")
    capsys.readouterr()
    assert record(BATCH | dict(snapshot_id=snapshot_id_of(tree), row=row), run) == 0
    token = capsys.readouterr().out.strip()
    config = Path(".dokimos/config.toml")
    prior = config.read_text()
    if cause == "history":
        await browser.page.evaluate("history.pushState({},'', '/items/2')")
    elif cause == "reset":
        assert await open_page() != tree
    elif cause == "role":
        await browser.page.evaluate("document.querySelector('#role').innerText='Manager'")
    elif cause == "late":
        await browser.page.evaluate("""setTimeout(() => {
            document.querySelector('#role').innerText='Manager';
            document.querySelector('button').disabled=false;
        }, 500)""")
    elif cause == "duplicate":
        assert tree.count("button Details") == 2
    elif cause == "ambiguous":
        await browser.page.evaluate("document.body.append(document.querySelector('h1').cloneNode(true))")
    elif cause == "login":
        await browser.page.goto(browser.cfg.app.base_url.rstrip("/") + "/redirect")
    else:
        config.write_text(prior + "\nheadless=false\n")
    try:
        result = await browser.act([Step("click", "role:button:Details", scope=row)], token)
    finally:
        if cause == "config":
            config.write_text(prior)
    assert not result.ok and result.steps_completed == 0
    if cause != "login":
        assert await browser.page.title() == ""
    assert record(DECISION | dict(case="C1"), run) == (1 if cause in ("login", "config") else 0)


async def test_a_record_that_changes_between_steps_stays_locked(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    """The row changes as the check reads it. Prerequisite checks read visibility first."""
    run = "changed-between-steps"
    await browser.reset(reload_auth=False)
    assert (await browser.act([Step("goto", "/items/1")])).ok
    await browser.page.set_content(HEADER + ROW)
    row = ref(tree := await browser.snapshot(), "row(?!group)")
    await browser.page.evaluate("""() => {
        const state = document.querySelector('.state');
        let prerequisite = false;
        state.checkVisibility = () => prerequisite = true;
        Object.defineProperty(state, 'innerText', {get() {
            if (!prerequisite) queueMicrotask(() => state.textContent = 'Done');
            prerequisite = false;
            return state.textContent;
        }});
    }""")
    decision, batch = DECISION | dict(live=LIVE), BATCH | dict(snapshot_id=snapshot_id_of(tree), row=row)
    assert record(start("run"), run) == 0
    assert record(decision, run) == 0
    capsys.readouterr()
    assert record(batch, run) == 0
    token = capsys.readouterr().out.strip()
    read = Step("check", "css:.state", "text=Pending", scope=row)
    result = await browser.act([read, Step("click", "role:button:Details", scope=row)], token)
    assert result.steps_completed == 1 and "Stale reference (changed)" in str(result.error)
    assert await browser.page.title() == ""
    assert record(decision | dict(attempt=2), run) == 0
    assert record(batch | dict(attempt=2), run) == 1
    assert "Record locked by an uncertain action" in capsys.readouterr().err
