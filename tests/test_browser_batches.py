import asyncio
import re
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import msgspec
import pytest
from playwright.async_api import (
    Route,
)

from browser_harness import HOME, Harness, cancel_in, frame_scopes, home_snapshot, ref
from browser_harness import app as app
from browser_harness import browser as browser
from browser_harness import empty_database as empty_database
from dokimos.browser import auth
from dokimos.browser.connection import Browser
from dokimos.browser.monitors import Monitor
from dokimos.core.api import ApiResult
from dokimos.core.config import App
from dokimos.core.models import Act, StepResult
from dokimos.core.models import MacroStep as Step
from synthetic_app import snapshot_id_of

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def test_blocked_before_navigation(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    await app.act([HOME])
    forbidden = AsyncMock(side_effect=AssertionError("Unexpected navigation"))
    monkeypatch.setattr(app.page, "goto", forbidden)
    for url in ("https://example.com", "//example.test/path", "file:///tmp", "http://user@127.0.0.1"):
        result = await app.act([Step("goto", url), Step("click", "css:#events")], run_id="demo")
        assert not result.ok and result.steps_completed == 0 and result.screenshot_path
        shot = Path(result.screenshot_path)
        assert shot.parent == Path(".dokimos/runs/demo") and shot.name.startswith("fail-")
        assert shot.read_bytes().startswith(b"\x89PNG")
        assert stat.S_IMODE(shot.stat().st_mode) == 0o600
    forbidden.assert_not_called()
    for steps in ([], [HOME] * 21):
        with pytest.raises(ValueError, match="Use 1 to 20 steps"):
            await app.act(steps, "demo")
    with pytest.raises(ValueError, match="Invalid run"):
        await app.act([HOME], "../outside")


async def test_screenshot_write_off_loop(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = threading.get_ident()
    create = tempfile.NamedTemporaryFile

    def check_thread(*args: Any, **kwargs: Any) -> object:
        assert threading.get_ident() != owner
        return create(*args, **kwargs)

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", check_thread)
    result = await app.act([HOME], screenshot=True, run_id="worker")
    assert result.ok and result.screenshot_path
    assert Path(result.screenshot_path).read_bytes().startswith(b"\x89PNG")


async def test_batch_validation_before_input(app: Harness) -> None:
    scope = frame_scopes(await home_snapshot(app))[0]
    await app.page.evaluate("""() => {
        window.eventsSeen = [];
        for (const event of ['click', 'keydown'])
            document.addEventListener(event, () => eventsSeen.push(event));
    }""")
    for invalid in (
        Step("wait"),
        Step("wait", ""),
        Step("wait", " \t"),
        Step("wait", value="3000"),
        Step("wait", "text:Open", "private"),
        Step("click"),
        Step("click", "text:Open", "private"),
        Step("hover", " "),
        Step("hover", "text:Open", "private"),
        Step("check", value="visible"),
        Step("check", "text:Open"),
        Step("fill", value="private"),
        Step("fill", "css:#note"),
        Step("select", value="private"),
        Step("select", "css:#region"),
        Step("eval"),
        Step("eval", value="  "),
        Step("eval", "private", "private"),
        Step("eval", value="private", save_as="name"),
        Step("scroll", scope=scope),
        Step("field_state", "e1"),
        Step("back", scope=scope),
        Step("reload", save_as="name"),
        Step("goto", "/spaces", scope=scope),
        Step("goto", "/spaces", save_as="name"),
        Step("goto", "/spaces", scope=""),
        Step("goto"),
        Step("goto", "  "),
        Step("goto", value="/private"),
        Step("goto", value=app.cfg.app.base_url + "/private"),
        Step("goto", "/spaces", value=""),
        Step("goto", "/spaces", value="/private"),
        Step("press", value="Tab", scope=scope),
        Step("press", value=""),
        Step("press", "css:#note"),
        Step("press", value="Tab", save_as="name"),
        Step("press", " ", "Tab", scope="s0:f999"),
        Step("press", "", "Tab", scope=""),
    ):
        result = await app.act([Step("click", "text:Open"), invalid])
        assert not result.ok and result.steps_completed == 0 and invalid.op in str(result.error)
        if invalid.op == "wait":
            assert "target" in str(result.error) and "value" in str(result.error)
            assert "private" not in str(result.error)
        if invalid.op == "goto":
            assert "target" in str(result.error) and "private" not in str(result.error)
    assert await app.page.evaluate("eventsSeen") == []
    pressed = await app.act([Step("press", "css:#amount", "a", scope=scope), Step("press", value="b")])
    assert pressed.ok, pressed.error
    assert await app.page.frame_locator("#form").locator("#amount").input_value() == "ab"

    await app.snapshot()
    learned = Step("fill", "css:#note", "demo", save_as="100")
    assert (await app.act([learned])).ok
    assert (await app.act([Step("goto", "/spaces"), HOME, Step("wait", "100")])).ok
    unknown = await app.act([HOME, Step("wait", "101")])
    assert not unknown.ok and unknown.steps_completed == 1 and "Unknown intent" in str(unknown.error)
    assert unknown.check_failed is msgspec.UNSET


async def test_blank_values_can_clear_controls_and_press_space(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <select aria-label="Kind"><option>A</option><option value="">None</option></select>
        <input aria-label="Note" value="note">
    """)
    result = await app.act(
        [
            Step("select", "css:select", ""),
            Step("fill", "css:input", ""),
            Step("press", value=" "),
            Step("press", "css:input", "Shift+A"),
            Step("check", "css:button", "count=000000000"),
        ]
    )
    assert result.ok and await app.page.locator("select").input_value() == ""
    assert await app.page.locator("input").input_value() == " A"


async def test_bad_selector_or_check_never_reaches_first_input(app: Harness) -> None:
    tree = await home_snapshot(app)
    frame = frame_scopes(tree)[0]
    button = ref(tree, "button Open")
    for bad in (
        Step("click", "role:button"),
        Step("wait", "role:"),
        Step("hover", "role::private"),
        Step("wait", "role:button: "),
        Step("check", "role:button:password=private", "visible"),
        Step("check", "role:nonexistent:Open", "count=0"),
        Step("check", "text:password=private", "visible"),
        Step("check", "css:input[value=private]", "count=0"),
        Step("check", "css:   ", "count=0"),
        Step("wait", "css:["),
        *(
            step
            for target in ("css:#", "css:.", "css:button,,input", "css:[id", "css:[id=")
            for step in (Step("check", target, "visible"), Step("wait", target))
        ),
        Step("fill", "testid:", "private"),
        Step("select", "text: ", "private"),
        Step("press", "bad:private", "Tab"),
        Step("wait", "s0:private"),
        Step("check", "cached", "visible", scope=frame),
        Step("wait", button, scope=frame),
        Step("hover", frame),
        Step("check", "text:Open", "visible", save_as="private"),
        Step("wait", "css:#note", save_as="x" * 301),
        Step("wait", "css:#note", save_as="password=private"),
        *(
            Step("check", "text:Open", value)
            for value in (
                "unpressed",
                "count=-1",
                "count=1.0",
                "count=١",
                "count=1000000000",
                "text= ",
                "text=" + "x" * 301,
                "text=password=private",
            )
        ),
    ):
        result = await app.act([Step("click", "text:Open"), bad])
        assert result.steps_completed == 0 and result.error and "private" not in str(result), bad
        assert not result.screenshot_path and result.check_failed is msgspec.UNSET
    assert not await app.page.locator("dialog").is_visible()
    await app.page.set_content('<button title="A,,B">Open</button>')
    assert (await app.act([Step("wait", """css:button[title="A,,B"]:has-text('Open')""")])).ok


async def test_readiness_before_dependent_action(app: Harness) -> None:
    missing = await app.act([Step("goto", "/missing")])
    assert missing.ok and missing.evidence and missing.evidence["http"] == 1
    assert (await app.act([Step("goto", "/shell")])).ok
    page = app.page
    status = page.get_by_role("status")
    assert await status.inner_text() == "No access"
    marker = Step("wait", "text:Workspace ready")
    page.set_default_timeout(150)
    for label in ("No access", "Page unavailable"):
        await status.evaluate("(el,label)=>el.textContent=label", label)
        blocked = await app.act([marker, Step("click", "text:Open")])
        assert not blocked.ok and blocked.steps_completed == 0
        assert await page.evaluate("hits") == 0
    page.set_default_timeout(4000)
    await page.evaluate("""() => setTimeout(() => {
        document.querySelector('p').textContent='Workspace ready';
        const frame = document.createElement('iframe');
        frame.src='/frame/1';
        document.body.append(frame);
    }, 50)""")
    assert (await app.act([marker])).ok
    await page.frame_locator("iframe").frame_locator("iframe").get_by_text("Details").wait_for()
    current = await app.snapshot()
    outer, inner = frame_scopes(current)
    page.set_default_timeout(150)
    denied = await app.act(
        [
            Step("wait", "text:Details", scope=outer),
            Step("click", "text:Submit", scope=outer),
            Step("eval", value="() => 42", scope=outer),
        ]
    )
    assert not denied.ok and denied.steps_completed == 0 and not denied.eval_results
    assert await page.frame_locator("iframe").locator("#save").get_attribute("title") is None
    page.set_default_timeout(4000)
    stale = await app.snapshot(scope=outer)
    assert "Details" in stale
    assert not (await app.act([Step("eval", value="() => []", scope=inner)])).ok
    (inner,) = frame_scopes(stale)
    for selector in ("css:button[data-testid]", "role:button:Details", "testid:deep", "text:Details"):
        assert (await app.act([Step("wait", selector, scope=inner)])).ok
    assert (await app.act([marker, Step("click", "text:Open")])).ok
    assert await page.evaluate("hits") == 1


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        (Step("goto", value="/items/1"), "Omit value. Put the goto URL in target only."),
        (Step("goto", "/items/1", ""), "Omit value. Put the goto URL in target only."),
        (Step("goto", "/items/1", scope="f1", save_as="Items"), "Omit scope and save_as. Put the goto URL"),
        (Step("goto", " "), "(goto): Put the goto URL in target only."),
    ],
)
async def test_a_refused_goto_names_the_extra_fields(app: Harness, step: Step, reason: str) -> None:
    refused = await app.act([step])
    assert reason in str(refused.error) and refused.steps_completed == 0
    assert app.page.url == "about:blank"


async def test_the_documented_opening_waits_for_a_late_agency_and_its_request(app: Harness) -> None:
    guide = (Path(__file__).parents[1] / "skills/run/report.md").read_text()
    examples = [
        msgspec.json.decode(line) for line in guide.splitlines() if line.startswith('{"run_id":"BATCH_ID"')
    ]
    known, unknown = (
        next(x for x in examples if [s["op"] for s in x["steps"]] == ops)
        for ops in (["goto", "wait", "check"], ["goto"])
    )
    answered = asyncio.Event()

    async def answer(route: Route) -> None:
        await answered.wait()
        await route.fulfill(json={"data": {"agency": "Sample"}})

    await app.page.route("**/graphql/agency", answer)
    await app.page.route(
        "**/items",
        lambda route: route.fulfill(
            content_type="text/html",
            body="""<p id="agency">No Access</p><script>
            fetch('/graphql/agency').then(r => r.json()).then(() => {
                document.querySelector('#agency').textContent = 'Sample Agency'
            })</script>""",
        ),
    )
    early = await app.act(msgspec.convert(unknown["steps"], list[Step]), snapshot=True)
    assert early.evidence and early.evidence["graphql_incomplete"] == 1
    assert "No Access" in str(early.snapshot)
    asyncio.get_running_loop().call_later(2.5, answered.set)
    ready = await app.act(msgspec.convert(known["steps"], list[Step]), snapshot=True)
    assert ready.ok and ready.evidence and ready.evidence["graphql_incomplete"] == 0
    assert "Sample Agency" in str(ready.snapshot) and "No Access" not in str(ready.snapshot)


@pytest.mark.parametrize("timeout", [False, True])
async def test_later_attempt_cannot_hide_prerequisite_activity(
    app: Harness, capsys: pytest.CaptureFixture[str], timeout: bool
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    run = "prereq-timeout" if timeout else "prereq-activity"
    assert record(start("run", "/items/:id") | dict(selected=["C0"]), run) == 0
    key = dict(case="C0", attempt=1)
    decision = dict(
        kind="decision",
        **key,
        note="Check role",
        rule="Prerequisite",
        source="Plan",
        expected="Viewer",
        authorized=True,
    )
    assert record(decision, run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", **key, revision="abc", record="item1"), run) == 0
    token = capsys.readouterr().out.strip()
    await app.page.route(
        "**/startup",
        lambda route: route.fulfill(
            content_type="text/html",
            body="""<h1>Ready</h1><script>
            alert('private'); fetch('/500'); fetch('/graphql/bad'); fetch('/broken').catch(()=>{})
        </script>""",
        ),
    )
    await app.page.route("**/broken", lambda route: route.abort("connectionreset"))
    app.page.set_default_timeout(500)
    wait = Step("wait", "text:Missing" if timeout else "text:Ready")
    earlier = await app.act([Step("goto", "/startup"), wait], run_id=token)
    assert earlier.ok != timeout
    fresh = issue(capsys, attempt=2, run=run)
    assert (await app.act([HOME, Step("check", "text:Open", "visible")], run_id=fresh, screenshot=True)).ok
    claim = dict(
        kind="assessment",
        case="C0",
        attempt=2,
        batch=fresh,
        actual="Open visible",
        conclusion="match",
        decisive=True,
        explanation="Current attempt is clean",
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    gaps = [f"{kind} in {token}" for kind in ("dialog", "http", "http_failed", "graphql_incomplete")]
    assert "## C0 PASS" in text and "Execution Scope BLOCKED" in text and all(gap in text for gap in gaps)
    assert sorted(gaps, key=text.index) == sorted(gaps)
    assert record(dict(kind="review", resolved=gaps, evidence="Fixture injected startup activity"), run) == 0
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    assert "Execution Scope BLOCKED" in text and "acknowledged" in text and all(g in text for g in gaps)


async def test_observation_batches() -> None:
    from unittest.mock import MagicMock

    assert StepResult(False, 0, "").evidence is None
    base = "https://app.example.test"
    page = MagicMock()
    monitor = Monitor(page, App(base, ignore_noise=("/graphql/noise",), graphql_paths=("/query",)))
    listeners = {event: callback for (event, callback), _ in page.on.call_args_list}

    def response(path: str, body: object = None, kind: str = "xhr", method: str = "POST") -> MagicMock:
        url = base + path if path.startswith("/") else path
        req = MagicMock(url=url, redirected_from=None, resource_type=kind, method=method, failure=None)
        listeners["request"](req)
        return MagicMock(
            request=req,
            url=url,
            status=200,
            headers={"content-type": "application/json"},
            json=AsyncMock(return_value=body),
        )

    for ignored in (
        response("/graphql/noise"),
        response("https://other.test/graphql"),
        response("/other"),
        response("/graphql", kind="document"),
        response("/graphql", method="OPTIONS"),
    ):
        await listeners["response"](ignored)
        listeners["requestfinished"](ignored.request)
        ignored.json.assert_not_called()
    for _ in range(35):
        listeners["console"](MagicMock(type="error", text="token=hidden"))
    mixed = [{"data": {}}, {"errors": ["private", "private"]}, {"errors": ["private"]}]
    payload: object
    for payload in (mixed, {"data": {}}, {"data": None}, {"errors": []}, [], {}, 1, {"errors": 1}):
        item = response("/query", payload)
        await listeners["response"](item)
        listeners["requestfinished"](item.request)
    bad = response("/GraphQL")
    bad.json.side_effect = ValueError("private")
    await listeners["response"](bad)
    wrong = response("/GraphQL")
    wrong.headers = {}
    await listeners["response"](wrong)
    listeners["requestfinished"](response("/graphql").request)
    delayed = response("/graphql")
    started = asyncio.Event()
    finish = asyncio.Event()

    async def read() -> object:
        started.set()
        await finish.wait()
        return mixed

    delayed.json.side_effect = read
    task = asyncio.create_task(listeners["response"](delayed))
    await started.wait()
    details, counts, _ = monitor.drain()
    assert len(details) == 30 and "private" not in str(details) and "hidden" not in str(details)
    assert counts == dict(
        console=35,
        page=0,
        http=0,
        graphql_checked=2,
        graphql_errors=3,
        graphql_incomplete=10,
        incomplete_reading=1,
        incomplete_unexpected_shape=6,
        incomplete_failed=1,
        incomplete_unreadable_json=1,
        incomplete_unsupported_content=1,
    )
    assert monitor.busy
    assert not any(monitor.drain()[1].values())
    between = response("/graphql", mixed)
    unseen = response("/between")
    activity = monitor.drain()[1]
    assert activity.pop("unassigned_graphql") == 1 and not any(activity.values())
    assert monitor.checkpoint().counts == {"incomplete_requests": 2}
    assert not monitor.checkpoint().counts
    listeners["requestfinished"](unseen.request)

    async def first_batch() -> MagicMock:
        item = response("/graphql", mixed)
        await listeners["response"](between)
        between.json.assert_not_awaited()
        finish.set()
        await task
        return item

    pending, (_, following, _) = await monitor.run(first_batch)
    assert following["incomplete_pending"] == following["graphql_incomplete"] == 1
    assert not following["graphql_checked"] and not following["graphql_errors"]
    _, (_, empty, _) = await monitor.run(lambda: listeners["response"](pending))
    assert not any(empty.values()) and counts["graphql_errors"] == 3
    assert monitor.busy
    for item in (bad, wrong, delayed, pending, between):
        listeners["requestfinished"](item.request)
    assert not monitor.busy
    assert counts["graphql_incomplete"] == sum(v for k, v in counts.items() if k.startswith("incomplete_"))
    monitor.close()
    assert page.remove_listener.call_count == len(listeners)


async def test_fragment_navigation_preserves_query(app: Harness) -> None:
    assert (await app.act([Step("goto", "/items/1?filter=hidden-value")])).ok
    result = await app.act([Step("goto", "#private-fragment")])
    assert result.ok and result.query_keys == ("filter",)
    assert app.page.url.endswith("?filter=hidden-value#private-fragment")
    assert "hidden-value" not in str(result) and "private-fragment" not in str(result)


async def test_history_navigation_and_query_names(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    result = await app.act([Step("goto", "/items/1?z=private&token=secret&a=&z=other")])
    assert result.ok and result.query_keys == ("a", "z")
    assert "?" not in result.current_url and "secret" not in str(result)
    assert (await app.act([Step("reload")])).query_keys == ("a", "z")
    assert (await app.act([Step("back")])).ok
    denied = await app.act([Step("back")])
    assert denied.error and "Destination" in denied.error
    invalid = await app.act([Step("reload", "/items/1")])
    assert invalid.error and "without target" in invalid.error


async def test_burst_hover_waits_for_final_request(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
      <button onmouseenter="fetch('/delayed').then(() => {
        document.body.insertAdjacentHTML('beforeend', '<p>Ready result</p>');
      })">Search</button>
    """)

    async def delayed(route: Route) -> None:
        await asyncio.sleep(0.2)
        await route.fulfill(status=200, body="ready")

    await app.page.route("**/delayed", delayed)
    result = (
        await app.browser.execute(Act([Step("hover", "role:button:Search")], snapshot=True, burst=True))
    ).result
    assert result and result.ok and "Ready result" in str(result.snapshot)
    for step in (Step("eval", value="42"), Step("press", value="Enter")):
        rejected = (await app.browser.execute(Act([step], burst=True))).result
        assert rejected and rejected.error and "Burst" in rejected.error


async def test_burst_401_overrides_check_failure_after_final_settle(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <button onclick="fetch('/delayed')">Search</button>
        <p>Old results</p>
    """)

    async def delayed(route: Route) -> None:
        await asyncio.sleep(0.2)
        await route.fulfill(status=401, body="synthetic")

    await app.page.route("**/delayed", delayed)
    steps = [Step("click", "role:button:Search"), Step("check", "css:p", "text=New results")]
    result = (await app.browser.execute(Act(steps, burst=True))).result
    assert result and result.error and "Sign-in verified" in result.error
    assert result.check_failed is msgspec.UNSET and result.steps_completed == 1
    assert result.screenshot_path


@pytest.mark.parametrize(
    "scenario", ["repeated", "disabled", "different", "unexpected", "failed", "missing", "setup"]
)
async def test_repeated_check_keeps_both_endpoints(
    app: Harness, capsys: pytest.CaptureFixture[str], scenario: str
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    run = scenario
    repeat = scenario == "repeated"
    last = 29 if repeat else 2
    assert (await app.act([HOME])).ok
    assert record(start("run", "/items/:id") | dict(selected=["C0"]), run) == 0
    checkpoints = {}
    token = issue(capsys, run=run)
    for i in range(last + 1):
        if i == 0:
            if scenario == "setup":
                assert (await app.act([HOME, Step("wait", "text:Open")], run_id=token)).ok
                continue
        else:
            assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 0
            token = capsys.readouterr().out.strip()
        step = Step("check", "role:button:Open", "visible")
        if i == 1:
            if scenario == "disabled":
                await app.page.get_by_role("button", name="Open").evaluate("el => el.disabled=true")
            if scenario == "different":
                step = Step("check", "text:Sample", "visible")
            if scenario == "unexpected":
                await app.page.evaluate("console.error('private-sentinel')")
            if scenario == "failed":
                step = Step("check", "role:button:Missing", "visible")
        result = await app.act(
            [step], run_id=token, screenshot=i == last or (i == 0 and scenario != "missing")
        )
        assert result.ok != (i == 1 and scenario == "failed")
        if result.screenshot_path:
            checkpoints[i] = Path(result.screenshot_path)
    claim = dict(
        kind="assessment",
        case="C0",
        attempt=1,
        batch=token,
        actual="Open visible",
        decisive=True,
        conclusion="match",
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    images = list(Path(".dokimos/runs", run).glob("*.png"))
    if scenario in ("missing", "setup"):
        assert list(checkpoints) == [last] and "## C0 BLOCKED" in report
        return
    assert list(checkpoints) == ([0, last] if repeat else [0, 1, last])
    assert len(images) == report.count(".png") == len(checkpoints)
    assert report.count('"kind":"observation"') == last + 1
    assert f"{len(images)} captures · {sum(p.stat().st_size for p in images)} bytes" in report
    assert "private-sentinel" not in report
    if scenario == "failed":
        assert "check_failed" in report and "PASS 0 · FAIL 0 · BLOCKED 1" in report
    elif scenario == "unexpected":
        assert "unassigned_console" in report and "Execution Scope PASS" in report
    else:
        assert "PASS 1 · FAIL 0 · BLOCKED 0" in report
    if scenario == "disabled":
        checkpoints[1].chmod(0o400)
        assert main(argv=["report", run]) == 0
        assert "## C0 BLOCKED" in capsys.readouterr().out


@pytest.mark.parametrize(
    "before", ["other-case", "earlier-attempt", "other-record", "after-click", "missing-end", "same-case"]
)
async def test_transition_needs_its_own_start(
    app: Harness, capsys: pytest.CaptureFixture[str], before: str
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    scope = start("run", "/items/:id")
    cases = scope["cases"]
    assert isinstance(cases, list)
    cases[1]["transition"] = True
    assert record(scope, before) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<button onclick="this.textContent='Open'">Closed</button>""")
    source = "C0" if before == "other-case" else "C1"
    token = issue(capsys, source, run=before)
    click = Step("click", "role:button:Closed")
    closed = Step("check", "role:button:Closed", "visible")
    opened = Step("check", "role:button:Open", "visible")
    first, last = ([click, opened], [opened]) if before == "after-click" else ([closed], [click, opened])
    initial = await app.act(first, run_id=token, screenshot=True)
    assert initial.ok and initial.screenshot_path
    attempt = 2 if before == "earlier-attempt" else 1
    key = dict(case="C1", attempt=attempt)
    if source == "C0" or attempt == 2:
        token = issue(capsys, "C1", run=before, attempt=attempt)
    else:
        alias = "item2" if before == "other-record" else "item1"
        if before == "other-record":
            assert record(dict(kind="batch", **key, revision="abc", record=alias), before) == 1
            assert "Record alias" in capsys.readouterr().err
            legacy = Path(".dokimos/runs", before, "report.jsonl")
            legacy.write_text(legacy.read_text().replace(',"scoped":true', ""))
        assert record(dict(kind="batch", **key, revision="abc", record=alias), before) == 0
        token = capsys.readouterr().out.strip()
    final = await app.act(last, run_id=token, screenshot=before != "missing-end")
    assert final.ok and (final.screenshot_path is None) == (before == "missing-end")
    assert final.screenshot_path != initial.screenshot_path
    claim = dict(
        kind="assessment", **key, batch=token, actual="Closed to Open", decisive=True, conclusion="match"
    )
    assert record(claim, before) == 0
    assert main(argv=["report", before]) == 0
    assert ("## C1 PASS" if before == "same-case" else "## C1 BLOCKED") in capsys.readouterr().out


async def test_batch_recovery(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert record(start()) == 0
    token = issue(capsys)
    original = app.page.url
    with pytest.raises(ValueError, match="No journal found"):
        await app.act([HOME], run_id=token + "wrong")
    with pytest.raises(ValueError, match="No journal found"):
        await app.act([HOME], run_id="b.invalid.trial")
    journal = Path(".dokimos/runs/trial/report.jsonl")
    journal.chmod(0o644)
    with pytest.raises(ValueError, match="evidence"):
        await app.act([HOME], run_id=token)
    assert app.page.url == original
    journal.chmod(0o600)
    steps = [HOME, Step("eval", value="'private answer'"), Step("check", "role:button:Open", "hidden")]
    await app.act(steps, run_id=token)
    with pytest.raises(ValueError, match="already started"):
        await app.act(steps, run_id=token)
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 0
    second = capsys.readouterr().out.strip()
    assert second != token
    assert not (await app.act([HOME, steps[-1], Step("click", "role:button:Open")], run_id=second)).ok
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 1
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "private answer" not in report
    assert "check_failed" in report and ".dokimos/runs/trial/fail-" in report


@pytest.mark.parametrize("shared", [False, True])
async def test_cold_rejection_preserves_batch_without_launch(
    browser: Harness, shared: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    from report_helpers import issue, record, start

    run = "cold-shared" if shared else "cold-local"
    cfg = msgspec.structs.replace(
        browser.cfg, browser=msgspec.structs.replace(browser.cfg.browser, shared=shared)
    )
    transport = Mock(lost=False, call=AsyncMock(side_effect=AssertionError("Unexpected owner call")))
    driver = auth.BrowserDriver(open_context=Mock(side_effect=AssertionError("Unexpected launch")))
    cold = Browser(
        browser.browser.database, load_cfg=lambda: cfg, make_shared=lambda _c, _b: transport, driver=driver
    )
    try:
        assert record(start(), run) == 0
        token = issue(capsys, run=run)
        malformed = Act([Step("wait")], run_id=token)
        journal = Path(f".dokimos/runs/{run}/report.jsonl")
        written = journal.read_bytes()
        for _ in range(2):
            result = (await cold.execute(malformed)).result
            assert result and not result.ok and result.steps_completed == 0
            assert "wait" in str(result.error) and "same batch ID" in str(result.error)
            assert journal.read_bytes() == written
    finally:
        await cold.close()


@pytest.mark.parametrize(
    ("run", "steps", "reason"),
    [
        ("preflight-ref", [HOME, Step("wait", "e1")], "snapshot_id"),
        ("preflight-field", [Step("field_state", "remembered")], "target ref"),
        (
            "preflight-unpressed",
            [HOME, Step("check", "text:Open", "visible"), Step("check", "text:Open", "unpressed")],
            "pressed",
        ),
        ("preflight-status", [HOME, Step("check", "role:status", "visible")], "accessible name"),
        ("preflight-row", [HOME, Step("check", "role:rowheader", "count=6")], "accessible name"),
        ("preflight-blank", [HOME, Step("check", "role:button:  ", "visible")], "accessible name"),
        (
            "preflight-css",
            [
                HOME,
                Step("wait", "text:Open"),
                Step("check", "css:table[aria-label='Minutes by interval'] tbody tr", "count=3"),
            ],
            "simple CSS",
        ),
    ],
)
async def test_rejected_read_can_reuse_its_batch(
    app: Harness, capsys: pytest.CaptureFixture[str], run: str, steps: list[Step], reason: str
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert record(start(), run) == 0
    token = issue(capsys, run=run)
    invalid = await app.act(steps, run_id=token)
    assert reason in str(invalid.error) and invalid.steps_completed == 0
    if run == "preflight-unpressed":
        assert "Step 3" in str(invalid.error) and "unpressed" not in str(invalid.error)
    assert app.page.url == "about:blank"
    assert "same batch ID" in str(invalid.error)
    assert (await app.act([HOME], run_id=token, screenshot=True)).ok
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 0
    recovery = capsys.readouterr().out.strip()
    assert (await app.act([Step("wait", "text:Open")], run_id=recovery)).ok
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert '"error":"preflight"' not in report and "Uncertain action" not in report


@pytest.mark.parametrize(
    "snapshot, target",
    [(True, "Private order label"), (False, "Private order label"), (True, "Private order")],
)
async def test_opening_wait_recovery_uses_only_delivered_refs(
    app: Harness, capsys: pytest.CaptureFixture[str], snapshot: bool, target: str
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    run = "opening-wait"
    assert record(start(), run) == 0
    token = issue(capsys, run=run)
    assert (await app.act([HOME])).ok
    await app.page.set_content("<button>Private order label</button>")
    prior = snapshot_id_of(await app.snapshot())
    await app.page.route(
        "**/opening-wait",
        lambda route: route.fulfill(
            content_type="text/html", body="<button>Private order label</button>" * 2
        ),
    )
    app.page.set_default_timeout(250)
    steps = [
        Step("goto", "/opening-wait"),
        Step("wait", "text:" + target),
        Step("check", "css:h1", "visible"),
    ]
    result = await app.act(steps, run_id=token, snapshot=snapshot)
    error = str(result.error)
    assert not result.ok and result.steps_completed == 1 and result.screenshot_path
    assert "private" not in error.lower() and f"snapshot_id={prior}" not in error
    assert ("Several elements (2) match in main page" if target.endswith("label") else "timed out") in error
    assert main(argv=["report", run]) == 0
    assert '"error":"wait_timeout"' in capsys.readouterr().out
    hinted = re.findall(r"\b(?:f\d+)?e\d+\b", error)
    if snapshot:
        assert isinstance(result.snapshot, str)
        tree = result.snapshot
        assert hinted == re.findall(r"\b((?:f\d+)?e\d+) button Private order label", tree)
        assert len(hinted) == 2 and f"snapshot_id={snapshot_id_of(tree)}" in error
        chosen = hinted[0]
    else:
        assert result.snapshot is msgspec.UNSET
        assert not hinted and "No Snapshot is active for this page" in error and "browser_snapshot" in error
        tree = await app.snapshot()
        chosen = ref(tree, "button Private order label").split(":")[1]
    fresh = issue(capsys, attempt=2, run=run)
    recovered = await app.act([Step("wait", chosen)], run_id=fresh, snapshot_id=snapshot_id_of(tree))
    assert recovered.ok and recovered.steps_completed == 1


@pytest.mark.parametrize(
    ("run", "steps"),
    [
        ("skipped-write", [Step("wait", "text:Missing"), Step("click", "text:Open")]),
        ("check-before-write", [Step("check", "text:Missing", "visible"), Step("click", "text:Open")]),
        ("completed-write", [Step("click", "text:Open"), Step("wait", "text:Missing")]),
        ("unknown-wait-after-click", [Step("click", "text:Open"), Step("wait", "unknown-intent")]),
        ("select-after-write", [Step("click", "text:Open"), Step("select", "text:Open", "A")]),
        ("auth-before-write", [Step("goto", "/session"), Step("click", "text:Missing")]),
    ],
)
async def test_unsafe_batch_stays_locked(
    app: Harness, capsys: pytest.CaptureFixture[str], run: str, steps: list[Step]
) -> None:
    from report_helpers import issue, record, start

    assert record(start(), run) == 0
    token = issue(capsys, run=run)
    assert (await app.act([Step("goto", "/shell")])).ok
    app.page.set_default_timeout(200)
    failed = await app.act(steps, run_id=token, snapshot=True)
    assert not failed.ok and failed.snapshot is msgspec.UNSET
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 1
    assert "Record locked by an uncertain action. Never replay." in capsys.readouterr().err


CUSTOM_SELECT = """<p>Other</p><button>Go</button><input aria-label="Name">
    <button role="combobox" aria-label="Pattern" aria-expanded="false" onclick="
        this.setAttribute('aria-expanded', true); list.hidden = false">No Change</button>
    <ul id="list" role="listbox" hidden><li role="option">P-A</li></ul>
    <select aria-label="Region"><option value="n">North</option></select>
    <table><tr><td><input aria-label="Quantity"></td><td><button>Add</button></td></tr></table>
    <script>let events = 0;
        for (const kind of ['input', 'change', 'click']) addEventListener(kind, () => events++);
    </script>"""


@pytest.mark.parametrize(
    ("run", "steps", "reason"),
    [
        ("unnamed-snapshot", [Step("click", "e1")], "snapshot_id"),
        ("scoped-ref", [Step("fill", "{Name}", "v", scope="{Name}"), Step("wait", "text:Other")], "alone"),
        ("invalid-later", [Step("click", "text:Go"), Step("check", "text:Go", "unpressed")], "pressed"),
        ("unlisted-later", [Step("click", "text:Go"), Step("click", "s1:e999")], "Stale reference"),
        ("custom-select", [Step("select", "{Pattern}", "Private"), Step("wait", "text:Go")], "option's ref"),
        ("filled-row", [Step("fill", "{Quantity}", "2"), Step("click", "{Add}")], "fresh Snapshot"),
        ("missing-option", [Step("select", "{Region}", "Private")], "no such option"),
    ],
)
async def test_refused_write_allows_a_corrected_request(
    app: Harness, capsys: pytest.CaptureFixture[str], run: str, steps: list[Step], reason: str
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert record(start(), run) == 0
    assert (await app.act([Step("goto", "/shell")])).ok
    await app.page.set_content(CUSTOM_SELECT)
    tree = await app.snapshot()
    names = dict(Name="textbox Name", Pattern="combobox Pattern", Region="combobox Region")
    names |= dict(Quantity="textbox Quantity", Add="button Add")
    refs = {f"{{{key}}}": ref(tree, label) for key, label in names.items()}
    sent = [
        msgspec.structs.replace(
            step, target=refs.get(step.target or "", step.target), scope=refs.get(str(step.scope), step.scope)
        )
        for step in steps
    ]
    token = issue(capsys, run=run)
    refused = await app.act(sent, run_id=token)
    assert not refused.ok and refused.steps_completed == 0
    assert reason in str(refused.error) and "Private" not in str(refused.error)
    assert await app.page.evaluate("events") == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    after_admission = run in {"custom-select", "missing-option"}
    assert ('"error":"preflight"' in report) == after_admission and "Uncertain action" not in report
    next_token = issue(capsys, attempt=2, run=run) if after_admission else token
    if run == "custom-select":
        opened = await app.act([Step("click", refs["{Pattern}"])], run_id=next_token, snapshot=True)
        assert opened.ok and opened.snapshot and "option P-A" in opened.snapshot
    else:
        assert (await app.act([Step("wait", "text:Other")], run_id=next_token)).ok


@pytest.mark.parametrize("prior_entry", [False, True])
async def test_refused_select_preserves_the_previous_entry_state(app: Harness, prior_entry: bool) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(CUSTOM_SELECT)
    tree = await app.snapshot()
    if prior_entry:
        assert (await app.act([Step("fill", ref(tree, "textbox Name"), "Lee")])).ok
    refused = await app.act([Step("select", ref(tree, "combobox Pattern"), "P-A")])
    assert refused.steps_completed == 0 and "option's ref" in str(refused.error)
    add = await app.act([Step("click", ref(tree, "button Add"))])
    assert add.ok is not prior_entry
    if prior_entry:
        assert "fresh Snapshot" in str(add.error)
    assert await app.page.evaluate("events") == 1


async def test_an_open_custom_select_is_refused_and_its_option_can_be_clicked(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(CUSTOM_SELECT)
    opened = await app.act([Step("click", "role:combobox:Pattern")], snapshot=True)
    refused = await app.act([Step("select", ref(str(opened.snapshot), "combobox Pattern"), "P-A")])
    assert refused.steps_completed == 0 and "option's ref" in str(refused.error)
    assert (await app.act([Step("click", ref(str(opened.snapshot), "option P-A"))])).ok


@pytest.mark.parametrize("by_ref", [True, False])
@pytest.mark.parametrize(
    "options",
    [
        '<option value="North">South</option><option value="n">North</option>',
        '<option value="n">North</option><option value="North">South</option>',
        '<option value="n">North</option><option value="other">North</option>',
        '<option value="North">South</option><option value="North">East</option>',
    ],
)
async def test_ambiguous_select_stops_before_selection_or_save(
    app: Harness, by_ref: bool, options: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        f"""<select id="region" aria-label="Region" onchange="window.changed=true">
            <option value="">Choose</option>{options}</select>
        <button onclick="window.saved=region.selectedOptions[0].label">Save</button>"""
    )
    tree = await app.snapshot()
    region = ref(tree, "combobox Region") if by_ref else "role:combobox:Region"
    result = await app.act([Step("select", region, "North"), Step("click", "role:button:Save")])
    observed = await app.page.evaluate("[region.selectedIndex, window.changed, window.saved]")
    assert observed == [0, None, None]
    assert not result.ok and result.steps_completed == 0
    assert "multiple options" in str(result.error) and "North" not in str(result.error)


@pytest.mark.parametrize("replace", [False, True])
async def test_select_resolves_the_choice_when_the_field_becomes_enabled(app: Harness, replace: bool) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <select id="region" disabled onchange="window.changed=region.value">
            <option>Choose</option><option value="North">South</option>
        </select>
        <button onclick="window.saved=region.selectedOptions[0].label">Save</button>
    """)
    await app.page.evaluate(
        """replace => {
            const option = region.options[1];
            if (replace) { option.text = 'North'; option.value = 'n'; }
            setTimeout(() => {
                if (replace) { option.text = 'South'; option.value = 's'; }
                region.add(new Option('North', 'n'));
                region.disabled = false;
            }, 350);
        }""",
        replace,
    )
    result = await app.act([Step("select", "css:#region", "North"), Step("click", "role:button:Save")])
    observed = await app.page.evaluate("[region.selectedIndex, window.changed, window.saved]")
    if replace:
        assert observed == [2, "n", "North"] and result.ok
    else:
        assert observed == [0, None, None] and "multiple options" in str(result.error)


async def test_cancelled_select_cannot_act_on_a_late_option(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <select id="region"><option id="choice">Choose</option></select>
        <script>
        Object.defineProperty(choice, 'label', {get() {
            window.waiting = true;
            return 'Choose';
        }});
        </script>
    """)
    task = asyncio.create_task(app.act([Step("select", "css:#region", "North")]))
    await app.page.wait_for_function("window.waiting", timeout=2000)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await app.page.evaluate("region.add(new Option('North', 'n'))")
    await asyncio.sleep(0.15)
    assert await app.page.locator("select").input_value() == "Choose"


async def test_select_does_not_follow_a_new_match_after_reading_the_choice(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <select id="region"><option>Choose</option><option id="north" value="n">North</option></select>
        <script>
        Object.defineProperty(north, 'label', {get() {
            delete this.label;
            queueMicrotask(() => region.add(new Option('South', 'North'), this));
            return this.label;
        }, configurable: true});
        </script>
    """)
    result = await app.act([Step("select", "css:#region", "North")])
    assert result.ok, result.error
    assert await app.page.evaluate("[region.options.length, region.value]") == [3, "n"]


@pytest.mark.parametrize("label", ["North   East", "North East", "West"])
async def test_select_waits_for_a_late_option_through_its_label(app: Harness, label: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        """<label id="label">Region <select><option>Choose</option></select></label><script>setTimeout(() => {
            document.querySelector('select').insertAdjacentHTML(
                'beforeend', '<option value="n">North   East</option><option>West</option>');
        }, 300)</script>"""
    )
    assert (await app.act([Step("select", "css:#label", label)])).ok
    assert await app.page.locator("select").input_value() == ("West" if label == "West" else "n")


async def test_partial_table_check_needs_new_read_only_proof(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    run = "partial-table"
    assert record(start(page="/items/:id"), run) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content("<table><tr><td>North</td><td>11</td></tr></table>")
    row = Step("check", "css:tr", "visible")
    cell = Step("check", "role:cell:11", "visible")
    steps = [Step("wait", "css:table"), Step("check", "css:tr", "text=North11"), cell]
    failed = await app.act(steps, run_id=issue(capsys, run=run, expected="North 11"), screenshot=True)
    assert failed.check_failed and failed.steps_completed == 1 and failed.screenshot_path
    batch = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")
    assert record(batch, run) == 1
    assert "new read-only Attempt" in capsys.readouterr().err
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert "partial_check_failed" in report and "## C0 BLOCKED" in report
    fresh = issue(capsys, attempt=2, run=run, expected="North 11")
    with pytest.raises(ValueError, match="read-only Attempt"):
        await app.act([Step("click", "css:tr")], run_id=fresh)
    assert (await app.act([cell, row], run_id=fresh, screenshot=True)).ok
    claim = dict(kind="assessment", case="C0", attempt=2, batch=fresh, actual="North 11")
    assert record(claim | dict(decisive=True, conclusion="match"), run) == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert failed.screenshot_path in report and "## C0 PASS" in report


async def test_interrupted_batch(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from report_helpers import record, start

    assert record(start(), "interrupt") == 0
    assert (
        record(
            dict(
                kind="decision",
                case="C0",
                attempt=1,
                note="Confirmed",
                authorized=True,
                verified=True,
                source="User",
                rule="Current",
                expected="Open visible",
            ),
            "interrupt",
        )
        == 0
    )
    batch = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")
    capsys.readouterr()
    assert record(batch, "interrupt") == 0
    token = capsys.readouterr().out.strip()
    await app.act([HOME])
    task = asyncio.create_task(
        app.act([Step("eval", value="() => {window.saved=true;return new Promise(()=>{})}")], run_id=token)
    )
    await app.page.wait_for_function("window.saved===true", timeout=2000)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert record(batch, "interrupt") == 1
    assert "Record locked" in capsys.readouterr().err
    assert record(batch | {"record": "other"}, "interrupt") == 1
    assert "Record alias" in capsys.readouterr().err
    assert main(argv=["report", "interrupt"]) == 0
    assert "Uncertain action" in capsys.readouterr().out


async def test_recovered_transition(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from report_helpers import recovered_transition

    await recovered_transition(app.browser.execute, capsys)
    assert await app.page.evaluate("window.visits") == 1


@pytest.mark.parametrize("kind,action", [("console", "console.error"), ("dialog", "alert")])
async def test_quartz_retry(app: Harness, capsys: pytest.CaptureFixture[str], kind: str, action: str) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert record(start("run", "/items/:id") | dict(selected=["C0"]), "quartz") == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content(f"<button onclick=\"{action}('Selection failed')\">Flint</button>")
    note = None
    for n in (1, 2):
        token = issue(capsys, attempt=n, run="quartz")
        steps = [Step("click", "text:Flint")] if n == 1 else [Step("check", "text:Flint", "visible")]
        assert (await app.act(steps, run_id=token, screenshot=True)).ok
        assert (
            record(
                dict(
                    kind="assessment",
                    case="C0",
                    attempt=n,
                    batch=token,
                    actual="Flint present",
                    decisive=True,
                    conclusion="match",
                ),
                "quartz",
            )
            == 0
        )
        assert main(argv=["report", "quartz"]) == 0
        text = capsys.readouterr().out
        assert ("## C0 BLOCKED" if n == 1 else "Execution Scope PASS") in text
        assert f"{kind} in " in text
        if n == 1:
            note = dict(kind="review", acknowledged=[f"{kind} in {token}"], evidence="Known background")
            assert record(note, "quartz") == 0
            assert main(argv=["report", "quartz"]) == 0
            assert "## C0 BLOCKED" in capsys.readouterr().out
        else:
            assert note is not None
            assert record(note, "quartz") == 0
    if kind == "console":
        saved = Path(".dokimos/runs/quartz/report.jsonl").read_text()
        assert '"message":"[withheld] failed"' in saved and "Selection failed" not in saved


async def test_quartz_guard(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert record(start("run")) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content('<button onclick="this.remove()">Frost</button>')
    old = ref(await app.snapshot(), "button Frost")
    await app.snapshot()
    token = issue(capsys)
    refused = await app.act([Step("click", old)], run_id=token)
    assert not refused.ok and "same batch ID" in str(refused.error)
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "preflight" not in text and "Uncertain action" not in text
    result = await app.browser.execute(Act([Step("click", "text:Frost")]))
    assert result.error and "batch" in result.error
    assert await app.page.get_by_text("Frost").count() == 1
    assert main(argv=["report", "trial", "--finish"]) == 0
    assert (await app.act([Step("click", "text:Frost")])).ok


async def test_spool_scan(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from report_helpers import issue, record, start

    assert record(start("run"), "spool") == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<aside><h2>Spool</h2>"
        + "<button>Shard</button>" * 85
        + """
        <footer style="position:fixed;bottom:0">
        <button onclick="sheet.show()">Forge</button></footer></aside>
        <dialog id="sheet" aria-label="Cradle">
        <button aria-controls="ribbon" onclick="ribbon.hidden=false">Unfurl</button>
        <section id="threads"><input type="search" aria-label="Thread"></section>
        <button onclick="threads.append(threads.firstChild.cloneNode())">Weave</button>
        <button disabled>Fuse</button>
        <button onclick="hint.hidden=false">Bind</button>
        <span role="alert" id="hint" hidden>Check the spindle</span></dialog>
        <div id="ribbon" role="listbox" hidden><span role="option">Floe</span></div>
        <button aria-controls="deck" onclick="deck.hidden=false">Twist</button>
        <div role="menu" id="deck" hidden><button>Hold</button>
        <button hidden id="melt" onclick="ice.showModal()">Dissolve</button></div>
        <dialog id="ice" aria-label="Thaw"></dialog>"""
    )

    miss = await app.snapshot(find="button Forge")
    assert "never proves absence" in miss
    tree = await app.snapshot()
    while "next=" in tree:
        tree = await app.snapshot(cursor=tree.split("next=")[1].split()[0])
    assert "button Forge" in tree and "Scan complete" in tree
    for n, name in enumerate(["Forge", "Unfurl", "Weave", "Bind", "Twist", "Dissolve"], 1):
        if name == "Dissolve":
            assert "button Dissolve" not in tree
            await app.page.evaluate("melt.hidden=false")
        token = issue(capsys, run="spool", attempt=n)
        assert (await app.act([Step("click", "text:" + name)], run_id=token)).ok
        tree = await app.snapshot(find="Cradle")
        assert "Unfiltered" in tree
        page = tree
        while "next=" in page:
            page = await app.snapshot(cursor=page.split("next=")[1].split()[0])
            tree += page
        if n == 2:
            assert "option Floe" in tree and "listbox" in tree
        if n == 3:
            assert "Additional searchbox Thread" in tree and "screenshot" in tree
        if n == 4:
            assert "Check the spindle" in tree
        if n == 6:
            assert "dialog Thaw" in tree


async def test_glacier_hover_and_toasts(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <button aria-describedby="tip" onmouseenter="tip.hidden=false" onmouseleave="tip.hidden=true">Pin</button>
    <div role="tooltip" id="tip" hidden>Holds the flake</div>
    <div aria-live="polite"><div id="note" role="status">First ice</div>
    <div id="note" role="status">Second ice</div></div>
    <button onclick="setTimeout(()=>document.querySelector('[role=status]').remove(),5)">Expire</button>""")
    assert "Holds the flake" not in await app.snapshot()
    assert (await app.act([Step("hover", "text:Pin")])).ok
    shown = await app.snapshot()
    assert "Holds the flake" in shown and "First ice" in shown and "Second ice" in shown
    assert (await app.act([Step("click", "text:Expire")])).ok
    await app.page.get_by_text("First ice").wait_for(state="detached")
    after = await app.snapshot()
    assert "First ice" not in after and "Second ice" in after and "Holds the flake" not in after
    assert "never proves absence" in await app.snapshot(find="First ice")


async def test_glacier_calendar(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <dialog open><input aria-label="Day">
    <button aria-controls="days" onclick="days.hidden=false">Calendar</button>
    <input type="number" aria-label="Duration" min="1" value="1">
    <button onclick="document.querySelector('[type=number]').stepUp()">Later</button></dialog>
    <div hidden id="days" role="grid"><div role="row"><button role="gridcell"
       onclick="document.querySelector('input').value='14'">14</button></div></div>""")
    assert (await app.act([Step("click", "text:Calendar")])).ok
    opener = ref(await app.snapshot(), "button Calendar")
    day = ref(await app.snapshot(scope=opener), "gridcell 14")
    assert (await app.act([Step("click", day), Step("click", "text:Later")])).ok
    assert await app.page.get_by_label("Day").input_value() == "14"
    assert await app.page.get_by_label("Duration").input_value() == "2"


async def test_glacier_state(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <div role="tablist"><button role="tab" aria-selected="true">Forecast</button></div>
    <button role="switch" aria-checked="false" onclick="this.ariaChecked='true'">Rain</button>
    <div role="tree"><div role="treeitem" aria-expanded="true">Drifts</div></div>
    <input type="range" aria-label="Depth">
    <span>Hail<button id=":w1:" onclick="this.parentElement.remove();count.innerText='Filters 1'">
    Remove hail</button></span><button id="count">Filters 2</button>""")
    before = await app.snapshot()
    assert "tab Forecast [selected=True]" in before and "switch Rain" in before
    assert "treeitem Drifts [expanded=True]" in before and "slider Depth" in before
    old = ref(before, "button Filters 2")
    assert (await app.act([Step("click", "text:Rain"), Step("click", "text:Remove hail")])).ok
    assert "Stale reference" in str((await app.act([Step("click", old)])).error)
    after = await app.snapshot()
    assert "switch Rain [checked=True]" in after and "Filters 1" in after and "Remove hail" not in after


async def test_glacier_typed_confirmation(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <dialog open aria-label="Shelf"><button data-testid="go">Proceed</button></dialog>
    <dialog open aria-label="Verify"><input aria-label="Phrase" oninput="finish.disabled=this.value!='thaw'">
    <button data-testid="go" disabled id="finish">Proceed</button></dialog>""")
    dialog = ref(await app.snapshot(), "dialog Verify")
    assert (await app.act([Step("check", "testid:go", "disabled", scope=dialog)])).ok
    assert (await app.act([Step("fill", "role:textbox:Phrase", "thaw", scope=dialog)])).ok
    dialog = ref(await app.snapshot(), "dialog Verify")
    assert (await app.act([Step("check", "testid:go", "enabled", scope=dialog)])).ok


async def test_glacier_modules(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <nav><button data-testid="swap" onclick="notice.showModal()">Switch</button></nav>
    <iframe id="winter" srcdoc="<h1>Flurries</h1>"></iframe>
    <iframe hidden id="spring" srcdoc="<h1>Blossoms</h1>"></iframe>
    <dialog id="notice"><p>Discard edits</p>
    <button onclick="winter.hidden=true; spring.hidden=false; notice.close()">Continue</button></dialog>""")
    tree = await app.snapshot()
    assert "Flurries" in tree and "Blossoms" not in tree
    assert (await app.act([Step("click", "testid:swap")])).ok
    tree = await app.snapshot()
    assert "Discard edits" in tree and "Blossoms" not in tree
    assert (await app.act([Step("click", "text:Continue")])).ok
    tree = await app.snapshot()
    assert "Blossoms" in tree and "Flurries" not in tree


@pytest.mark.parametrize("state", ["Loading flakes", "Access withheld"])
async def test_glacier_not_ready(app: Harness, state: str) -> None:
    assert (await app.act([HOME])).ok
    busy = state.startswith("Loading")
    role = "progressbar" if busy else "alert"
    await app.page.set_content(f"""
    <main aria-busy="{str(busy).lower()}"><div role="{role}" aria-label="{state}">{state}</div>
    <canvas role="img" aria-label="Drift map"></canvas></main>""")
    tree = await app.snapshot()
    assert state in tree and "Drift map" in tree
    assert "Canvas content not observable" in tree
    result = await app.act([Step("check", "text:Flake records ready", "visible")])
    assert not result.ok and result.check_failed


async def test_selected_api_status(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from report_helpers import api_click

    text = await api_click(app.browser.execute, capsys, "send()")
    assert "## C0 PASS" in text and "API PATCH /orders/:id 200 · observed 200" in text
    from dokimos.surface.cli import main

    assert main(argv=["audit", "--detail", "--run", "trial"]) == 0
    detail = capsys.readouterr().out
    assert "/orders" not in detail
    assert msgspec.json.decode(detail)["latest_run"]["checks"] == {"api/matched": 1}


@pytest.mark.parametrize(
    ("action", "status", "verdict", "observation"),
    [
        ("send()", 201, "FAIL", "observed 200"),
        ("send(); send()", 200, "BLOCKED", "Gap · ambiguous"),
        ("fetch('/orders/1'); setTimeout(send, 20)", 200, "BLOCKED", "Gap · ambiguous"),
        ("send(); setTimeout(() => fetch('/orders/1'), 20)", 200, "BLOCKED", "Gap · ambiguous"),
        ("send('/orders/2')", 200, "BLOCKED", "Gap · incomplete"),
        ("setTimeout(send, 20)", 200, "BLOCKED", "Gap · unattributed"),
        ("fetch('/orders/1')", 200, "BLOCKED", "Gap · incomplete"),
        ("send('/orders/1?secret=fixture-private')", 200, "BLOCKED", "Gap · unattributed"),
    ],
)
async def test_api_result_cannot_be_overruled_by_a_claim(
    app: Harness,
    capsys: pytest.CaptureFixture[str],
    action: str,
    status: int,
    verdict: str,
    observation: str,
) -> None:
    from report_helpers import api_click

    text = await api_click(app.browser.execute, capsys, action, status=status)
    assert f"## C0 {verdict}" in text and f"API PATCH /orders/:id {status} · {observation}" in text


async def test_unrelated_http_error_still_blocks_a_matching_api_check(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from report_helpers import api_click

    async def reject(route: Route) -> None:
        await route.fulfill(status=422)

    await app.act([HOME])
    await app.page.route("**/invalid", reject)
    text = await api_click(app.browser.execute, capsys, "send(); fetch('/invalid')")
    assert "API PATCH /orders/:id 200 · observed 200" in text
    assert "## C0 BLOCKED" in text and "http in " in text


async def test_api_redirect_keeps_the_case_blocked(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from report_helpers import api_click

    async def redirect(route: Route) -> None:
        await route.fulfill(status=302, headers={"Location": "/other"})

    await app.act([HOME])
    await app.page.route("**/orders/1", redirect)
    text = await api_click(app.browser.execute, capsys, "send()")
    assert "## C0 BLOCKED" in text and "Gap · redirect" in text


async def test_torn_api_observation_never_confirms_a_save(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import api_click

    assert "observed 200" in await api_click(app.browser.execute, capsys, "send()")
    journal = Path(".dokimos/runs/trial/report.jsonl")
    data = journal.read_bytes()
    prefix, status, _ = data.partition(b'"api":{"status":200}')
    assert status
    torn = prefix + status
    journal.write_bytes(torn)
    assert main(argv=["report", "trial"]) == 1
    report = capsys.readouterr().out
    assert "Interrupted" in report and "Uncertain action" in report and "## C0 BLOCKED" in report
    assert "observed 200" not in report
    assert journal.read_bytes() == torn


async def passive_check(
    app: Harness,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    *,
    page: str = "/items/:id",
    target: str = "",
    path: str = "/items/1",
) -> Act:
    """Issue one batch that verifies a Save response or scans the page around a UI Check."""
    from report_helpers import decision, record, start

    save = "fetch('/orders/1', {method: 'PATCH'})"
    inner = "<button id=cart>Inner</button>" + (
        "<iframe sandbox srcdoc='x'></iframe>" if kind == "frame" else ""
    )
    body = f"""<button onclick="{save}">Save</button><iframe id="outer" srcdoc="{inner}"></iframe>"""
    script = f"() => {{document.body.innerHTML = `{body}`}}"
    assert (await app.act([Step("goto", path), Step("eval", value=script)])).ok
    await app.page.frame_locator("iframe").get_by_role("button").wait_for()
    tree = await app.snapshot()
    api = kind == "api"
    scan = dict(frames=["#outer"], region="#cart") if kind == "frame" else {}
    check = (
        dict(api=dict(method="PATCH", path="/orders/:id", status=200)) if api else dict(accessibility=scan)
    )
    case = dict(id="C0", intent="CHECK BEHAVIOR", criteria=["AC1"], pages=[page], prerequisites=[], **check)
    assert record(start("run", page) | dict(cases=[case], selected=["C0"])) == 0
    assert record(decision("C0") | dict(source="User", expected="API PATCH /orders/:id 200")) == 0
    capsys.readouterr()
    batch = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")
    selected = {"verify_api" if api else "scan": True}
    assert record(batch | selected | dict(snapshot_id=snapshot_id_of(tree))) == 0
    control = target if ":" in target else ref(tree, f"button {target or 'Save'}")
    step = Step("click", control) if api else Step("check", control, "visible")
    return Act([step], capsys.readouterr().out.strip(), screenshot=True)


@pytest.mark.parametrize(
    "page,path,evidence",
    [
        ("/catalog/:id/step/1", "/catalog/blue/step/1", None),
        ("/step/1", "/step/1", None),
        ("/catalog/:id/step/:id", "/catalog/blue/step/1", None),
        ("/catalog/:id/step/2", "/catalog/1/step/2", ApiResult(200)),
        ("/catalog/:id/step/1", "/catalog/2/step/1", ApiResult(gap="incomplete")),
    ],
)
async def test_api_record_comes_from_the_mapped_page_before_save(
    app: Harness, capsys: pytest.CaptureFixture[str], page: str, path: str, evidence: ApiResult | None
) -> None:
    from dokimos.core.report import load_run
    from dokimos.store import navigation
    from test_verified import mapped

    mapped(app.conn)
    app.conn.execute("INSERT INTO page_nodes VALUES(?,1)", (navigation.ensure_page(app.conn, page),))
    cmd = await passive_check(app, capsys, "api", page=page, path=path)
    await app.page.evaluate("() => {window.clicks = 0; window.onclick = () => clicks++}")
    result = (await app.browser.execute(cmd)).result
    assert result
    saved = load_run("trial").observations("C0")
    if evidence:
        assert result.ok and len(saved) == 1 and saved[0].api == evidence
    else:
        assert not saved and not result.ok and result.steps_completed == 0
        assert "record ID" in str(result.error) and "blue" not in str(result.error)
    sent = int(evidence is not None)
    assert await app.page.evaluate("clicks") == sent
    assert (
        await app.page.evaluate("performance.getEntriesByName(location.origin + '/orders/1').length") == sent
    )


async def test_older_expected_error_batch_remains_readable_but_cannot_send_a_write(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main

    cmd = await passive_check(app, capsys, "api")
    journal = Path(".dokimos/runs/trial/report.jsonl")
    legacy = journal.read_text().replace('"status":200', '"status":422')
    legacy = legacy.replace("/orders/:id 200", "/orders/:id 422")
    journal.write_text(legacy)
    assert main(argv=["report", "trial"]) == 0
    assert "HTTP 422" in capsys.readouterr().out
    refused = await app.browser.execute(cmd)
    assert refused.error and "HTTP 422" in refused.error and "No step" in refused.error
    assert await app.page.evaluate("performance.getEntriesByName(location.origin + '/orders/1').length") == 0
    assert journal.read_text() == legacy


def page_listeners(app: Harness) -> list[int]:
    events = ("request", "response", "requestfinished")
    return [len(app.page._impl_obj.listeners(event)) for event in events]


@pytest.mark.parametrize(
    "kind,stages",
    [
        *((kind, (stage,)) for kind in ("scan", "api") for stage in ("CDPSession.send", "CDPSession.detach")),
        ("frame", ("ElementHandle.content_frame",)),
        ("frame", ("ElementHandle.content_frame", "JSHandle.dispose")),
        ("frame", ("BrowserContext.new_cdp_session", "CDPSession.send")),
        ("frame", ("BrowserContext.new_cdp_session", "CDPSession.detach")),
    ],
)
async def test_cancelling_a_passive_check_keeps_the_completed_action(
    app: Harness, capsys: pytest.CaptureFixture[str], kind: str, stages: tuple[str, ...]
) -> None:
    from dokimos.core.report import load_run

    before = page_listeners(app)
    call = asyncio.create_task(app.browser.execute(await passive_check(app, capsys, kind)))
    later = await cancel_in(call, "Page.screenshot", *stages)
    with pytest.raises(asyncio.CancelledError):
        await call
    assert stages[-1] == "CDPSession.detach" or "CDPSession.detach" in later
    assert page_listeners(app) == before
    (saved,) = load_run("trial").observations("C0")
    assert saved.completed == 1 and saved.error is None and saved.screenshot
    evidence = saved.api if kind == "api" else saved.scan
    assert evidence and evidence.gap == "unavailable"


@pytest.mark.parametrize("kind", ["scan", "api"])
async def test_cancelling_the_action_of_a_passive_check_leaves_it_uncertain(
    app: Harness, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    from dokimos.core.report import load_run

    before = page_listeners(app)
    call = asyncio.create_task(app.browser.execute(await passive_check(app, capsys, kind)))
    assert "CDPSession.detach" in await cancel_in(call, "Page.screenshot")
    assert page_listeners(app) == before
    with pytest.raises(asyncio.CancelledError):
        await call
    assert load_run("trial").observations("C0") == []
    assert '"kind":"began"' in Path(".dokimos/runs/trial/report.jsonl").read_text()


@pytest.mark.parametrize(
    ("kind", "wrong", "reason"),
    [
        ("scan", dict(page="/orders"), "on a Page from this case"),
        ("scan", dict(target="Inner"), "in the main frame"),
        ("scan", dict(target="text:Save"), "in the main frame"),
        ("scan", dict(), "Stale reference"),
        ("api", dict(page="/orders"), "on a Page from this case"),
        ("api", dict(target="Inner"), "in the main frame"),
    ],
)
async def test_a_misplaced_passive_check_is_refused_before_it_starts(
    app: Harness, capsys: pytest.CaptureFixture[str], kind: str, wrong: dict[str, str], reason: str
) -> None:
    cmd = await passive_check(app, capsys, kind, **wrong)
    if not wrong:
        cmd = msgspec.structs.replace(
            cmd, steps=[Step("check", ref(await app.snapshot(), "button Save"), "visible")]
        )
    journal = Path(".dokimos/runs/trial/report.jsonl")
    issued = journal.read_bytes()
    refused = (await app.browser.execute(cmd)).result
    assert refused and not refused.ok and refused.steps_completed == 0
    assert "No step of this call ran" in str(refused.error) and reason in str(refused.error), refused.error
    assert journal.read_bytes() == issued


async def test_a_scan_covers_the_main_page_after_it_navigated_again(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.core.report import load_run

    assert (await app.act([HOME])).ok
    result = (await app.browser.execute(await passive_check(app, capsys, "scan"))).result
    assert result and result.ok, result
    (saved,) = load_run("trial").observations("C0")
    assert saved.scan and saved.scan.gap == "frames omitted" and len(saved.scan.rules) >= 4
