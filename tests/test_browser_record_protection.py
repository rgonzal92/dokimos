import asyncio
import re
from itertools import count
from typing import Any, Literal

import pytest
from playwright.async_api import (
    Page,
    Route,
)

from browser_harness import HOME, Harness, frame_scopes, home_snapshot, long_refs, ref
from browser_harness import app as app
from browser_harness import browser as browser
from browser_harness import empty_database as empty_database
from dokimos.browser.monitors import Monitor
from dokimos.browser.session import LivePage
from dokimos.core.models import Act, Snapshot
from dokimos.core.models import Locator as SavedLocator
from dokimos.core.models import MacroStep as Step
from dokimos.store import navigation as nav

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def test_boundary_settle_runs_before_each_later_entry_and_captures_debounced_xhr(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "".join(f'<input id="f{i}" aria-label="Field {i}">' for i in range(5))
        + """<input id="debounced" aria-label="Search"
            oninput="setTimeout(() => fetch('/graphql', {method:'POST'}), 25)">"""
    )
    settle_calls = 0
    settling = asyncio.Event()

    async def counted_settle(monitor: Monitor) -> None:
        nonlocal settle_calls
        settle_calls += 1
        settling.set()
        await monitor.settle()

    app.settle_hook = counted_settle
    checks = [Step("check", "css:#f0", "visible"), Step("check", "css:input", "count=6")]
    assert (await app.act(checks)).ok and settle_calls == 0
    silent_steps = [Step("fill", f"css:#f{i}", f"val{i}") for i in range(5)]
    res = await app.act(silent_steps)
    assert res.ok and res.steps_completed == 5
    # Each later fill waits for a re-sort before focus. One final wait collects late activity.
    assert settle_calls == 4 + 1
    await app.snapshot()
    settle_calls = 0
    burst = (await app.browser.execute(Act(silent_steps[:2], burst=True))).result
    assert burst and burst.ok and settle_calls == 1 + 1

    # Debounced onChange XHR (~25ms) triggered by fill is still settled and observed at batch end.
    await app.snapshot()
    settle_calls = 0
    debounced = await app.act([Step("fill", "role:textbox:Search", "go")])
    assert debounced.ok and settle_calls == 1
    assert debounced.evidence and debounced.evidence["graphql_checked"] == 1
    assert debounced.evidence["graphql_errors"] == 1
    mixed = await app.act([Step("fill", "role:textbox:Search", "again"), *checks])
    assert mixed.ok and mixed.evidence and mixed.evidence["graphql_errors"] == 1
    # The later fill and batch end each wait once. Checks add no wait of their own.
    # The field is silent because a request that starts during a check rightly adds a wait.
    settle_calls = 0
    silent = await app.act([Step("fill", "role:textbox:Field 0", "again"), *checks])
    assert silent.ok and settle_calls == 2

    async def pending(route: Route) -> None:
        await settling.wait()
        await route.fulfill(status=503, body="")

    await app.page.route("**/pending", pending)
    for state in ("visible", "hidden"):
        settling.clear()
        async with app.page.expect_request("**/pending"):
            await app.page.evaluate("void fetch('/pending')")
        try:
            busy = await app.act([Step("check", "css:#f0", state)])
            assert busy.ok == (state == "visible")
            assert busy.evidence and busy.evidence["unassigned_http"] == 1
        finally:
            settling.set()


ENTRY = """<input aria-label="Start" value="8">
    <input aria-label="End"><select aria-label="Kind"><option>Late</option><option>Early</option></select>
    <button onclick="hits++">Save</button>"""


async def entry_form(app: Harness) -> dict[str, str]:
    """Show one entry form in a frame and return the Refs of its controls by name."""
    assert (await app.act([HOME])).ok
    await app.page.set_content("<iframe srcdoc='<p>Form</p>'></iframe>")
    html = f"<table><tr><td>Order</td><td>{ENTRY}</td></tr></table>"
    await app.page.frames[-1].set_content("<script>var hits = 0</script>" + html)
    tree = await app.snapshot()
    labels = dict(Start="textbox Start", End="textbox End", Kind="combobox Kind", Save="button Save")
    return {name: ref(tree, label) for name, label in labels.items()}


async def test_a_row_takes_one_entry_for_each_snapshot(app: Harness) -> None:
    refs = await entry_form(app)
    frame = app.page.frames[-1]
    fill = Step("fill", refs["Start"], "9")
    save = Step("click", refs["Save"])
    stopped = await app.act([fill, save])
    assert stopped.steps_completed == 0 and "fresh Snapshot" in str(stopped.error)
    assert await frame.get_by_label("Start").input_value() == "8"
    assert (await app.act([fill, Step("wait", refs["Start"])])).ok
    assert "fresh Snapshot" in str((await app.act([save])).error)
    choose = Step("select", ref(await app.snapshot(), "combobox Kind"), "Early")
    chosen = await app.act([choose, Step("wait", str(choose.target))])
    assert chosen.ok, chosen
    assert (await app.act([Step("click", ref(await app.snapshot(), "button Save"))])).ok
    assert await frame.evaluate("hits") == 1 and await frame.get_by_label("End").input_value() == ""


async def test_a_recycled_row_is_refused_even_when_only_a_field_differs(app: Harness) -> None:
    refs = await entry_form(app)
    assert (await app.act([Step("fill", refs["Start"], "9")])).ok
    frame = app.page.frames[-1]
    await frame.get_by_label("Start").fill("Other")
    for target in ("Save", "Start"):
        stale = await app.act([Step("wait", refs[target])])
        assert "Stale reference (changed)" in str(stale.error) and stale.steps_completed == 0


async def test_a_new_snapshot_ends_the_allowance_for_an_earlier_entry(app: Harness) -> None:
    refs = await entry_form(app)
    assert (await app.act([Step("fill", refs["Start"], "9")])).ok
    tree = await app.snapshot()
    save, scope = ref(tree, "button Save"), frame_scopes(tree)[0]
    frame = app.page.frames[-1]
    await frame.get_by_label("Start").fill("Other")
    assert (await app.act([Step("fill", "role:textbox:End", "17", scope=scope)])).ok
    stale = await app.act([Step("click", save)])
    assert "Stale reference" in str(stale.error) and stale.steps_completed == 0
    assert await frame.evaluate("hits") == 0


async def test_a_cancelled_entry_keeps_the_record_locked(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    """The page stalls right after the fill, so the read that follows it is still waiting."""
    from report_helpers import issue, record, start

    run = "cancelled-entry"
    assert record(start(), run) == 0
    refs = await entry_form(app)
    entry = app.page.frames[-1].get_by_label("Start")
    await entry.evaluate("""el => { el.oninput = () => setTimeout(() => {
        console.info('stalled');
        for (const end = performance.now() + 1500; performance.now() < end;);
    }); }""")
    # Fill checks skip a value over 1,000 characters.
    value = "9" * 1001
    async with app.page.expect_console_message(lambda message: message.text == "stalled"):
        fill = Step("fill", refs["Start"], value)
        call = asyncio.create_task(app.act([fill], run_id=issue(capsys, run=run)))
    await asyncio.sleep(0.2)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert await entry.input_value() == value
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 1
    assert "Record locked by an uncertain action" in capsys.readouterr().err


async def test_a_row_re_sorted_by_its_own_entry_never_sends_another_record(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <ul><li><input aria-label="Name"><button>Send</button></li>
            <li><input aria-label="Name"><button>Send</button></li></ul>
        <script>
        var stored = [], sent = [], names = ['A','B'];
        const fields = document.querySelectorAll('input');
        function show() { fields.forEach((field,i) => field.value = names[i]); }
        show();
        fields.forEach((field,i) => field.oninput = () => {
            stored.push(names[i]);
            setTimeout(() => { names.reverse(); show(); }, 20);
        });
        document.querySelectorAll('button').forEach((button,i) => button.onclick = () => sent.push(names[i]));
        </script>""")
    tree = await app.snapshot()
    edit = Step("fill", ref(tree, "textbox Name"), "Edited")
    send = Step("click", ref(tree, "button Send"))
    assert (await app.act([edit])).ok
    await app.page.wait_for_function("() => fields[0].value === 'B'")
    for action in (send, edit):
        stopped = await app.act([action])
        assert stopped.error and stopped.steps_completed == 0
    assert await app.page.evaluate("[stored,sent]") == [["A"], []]


@pytest.mark.parametrize("by", ["ref", "css"])
async def test_a_stale_field_is_refused_before_focus_can_lock_its_record(app: Harness, by: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Search" oninput="note.ariaLabel='Note for Pump B'">
        <input id="note" aria-label="Note for Pump A" onfocus="locked.push(this.ariaLabel)">
        <script>var locked = []</script>""")
    tree = await app.snapshot()
    note = ref(tree, "textbox Note for Pump A") if by == "ref" else "css:#note"
    stopped = await app.act([Step("fill", ref(tree, "textbox Search"), "pump"), Step("fill", note, "7")])
    assert stopped.error and stopped.steps_completed == 1
    assert await app.page.evaluate("[locked, document.activeElement.ariaLabel, note.value]") == [
        [],
        "Search",
        "",
    ]


async def test_a_picker_opens_and_saves_the_requested_value_once(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Name">
        <input aria-label="Date" onfocus="opens++; calendar.hidden=false; setTimeout(()=>day.focus(),20)"
            onblur="saves.push(this.value)">
        <div id="calendar" hidden><button id="day">Today</button></div>
        <script>var saves = [], opens = 0</script>""")
    tree = await app.snapshot()
    value = "2026-12-22"
    result = await app.act(
        [Step("fill", ref(tree, "textbox Name"), "Builder"), Step("fill", ref(tree, "textbox Date"), value)]
    )
    await app.page.wait_for_function("() => document.activeElement === day")
    assert await app.page.evaluate("[opens, saves]") == [1, [value]]
    assert result.ok and result.steps_completed == 2


async def test_a_field_that_changes_on_focus_receives_no_entry(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <h2 id="heading">Order A</h2>
        <input aria-label="Start">
        <input id="end" aria-label="End" onfocus="opens++; queueMicrotask(()=>other.focus())">
        <input id="other" aria-label="Other">
        <script>var opens=0, sent=[];
        document.onkeydown = document.oninput = e => sent.push(e.target.ariaLabel)</script>""")
    tree = await app.snapshot()
    result = await app.act([Step("fill", ref(tree, "textbox Start"), "9"), Step("fill", "css:#end", "7")])

    assert await app.page.evaluate("[opens,sent]") == [1, ["Start"]]
    assert result.steps_completed == 1 and result.error


@pytest.mark.parametrize("handler", ["inline", "end", "document"])
async def test_a_field_that_checks_each_input_needs_its_own_batch(
    app: Harness, capsys: pytest.CaptureFixture[str], handler: str
) -> None:
    from report_helpers import issue, record, start

    run = "validated"
    assert record(start(), run) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input id="first" aria-label="Start"><input id="end" aria-label="End"
            onbeforeinput="if(!event.isTrusted)event.preventDefault()">""")
    if handler != "inline":
        await app.page.evaluate(
            """target=>{
            end.removeAttribute('onbeforeinput');
            window[target].addEventListener('beforeinput',e=>{ if (!e.isTrusted) e.preventDefault() });
        }""",
            handler,
        )
    tree = await app.snapshot()
    first = Step("fill", ref(tree, "textbox Start"), "9")
    result = await app.act(
        [first, Step("fill", ref(tree, "textbox End"), "17")], run_id=issue(capsys, run=run)
    )
    assert result.steps_completed == 0 and "fresh Snapshot" in str(result.error)
    assert await app.page.evaluate("[first.value,end.value]") == ["", ""]
    fresh = issue(capsys, attempt=2, run=run)
    entered = await app.act([first], run_id=fresh, snapshot=True)
    assert record(dict(kind="batch", case="C0", attempt=2, revision="abc", record="item1"), run) == 0
    token = capsys.readouterr().out.strip()
    assert (await app.act([Step("fill", ref(str(entered.snapshot), "textbox End"), "17")], run_id=token)).ok
    assert await app.page.evaluate("[first.value,end.value]") == ["9", "17"]


async def test_a_late_change_of_record_cannot_use_a_newly_enabled_field(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Name" oninput="setTimeout(()=>{
            end.ariaLabel='Other';end.disabled=false},350)">
        <input id="end" aria-label="End" disabled onfocus="seen++"><script>var seen=0</script>""")
    tree = await app.snapshot()
    result = await app.act(
        [Step("fill", ref(tree, "textbox Name"), "Alex"), Step("fill", ref(tree, "textbox End"), "Hi")]
    )
    assert await app.page.evaluate("[seen,end.value]") == [0, ""]
    assert result.error and result.steps_completed == 1


async def test_a_form_cannot_submit_a_value_the_browser_replaced(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Name"><input id="amount" type="range" aria-label="Quantity" max="10"
        value="3" oninput="sent.push(this.value)"><button onclick="sent.push('save')">Submit</button>
        <script>var sent=[]</script>""")
    tree = await app.snapshot()
    result = await app.act(
        [
            Step("fill", ref(tree, "textbox Name"), "Alex"),
            Step("fill", ref(tree, "slider Quantity"), "99"),
            Step("click", ref(tree, "button Submit")),
        ]
    )
    assert await app.page.evaluate("[sent,amount.value]") == [[], "3"]
    assert result.error and "accept" in result.error and result.steps_completed == 0


async def test_a_form_can_cancel_the_second_edit(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Start"><input id="end" aria-label="End" value="15"
            oninput="seen.push('edited')">
        <script>var seen=[];
        end.onfocus=()=>end.addEventListener('beforeinput',e=>{seen.push(e.data);e.preventDefault()})</script>""")
    tree = await app.snapshot()
    result = await app.act(
        [Step("fill", ref(tree, "textbox Start"), "9"), Step("fill", ref(tree, "textbox End"), "17")]
    )
    assert await app.page.evaluate("[seen,end.value]") == [["17"], "15"]
    assert result.error and "accept" in result.error and result.steps_completed == 1


async def test_a_click_that_leaves_a_field_can_reach_a_moved_record(app: Harness) -> None:
    """A known gap: the click itself leaves the field. Tab with a Snapshot first avoids it."""
    assert (await app.act([HOME])).ok
    for tab in (False, True):
        await app.page.set_content("""
            <input aria-label="Search" onblur="names.reverse(); show()">
            <ul><li><h3></h3><button>Start</button></li><li><h3></h3><button>Start</button></li></ul>
            <script>
            var sent = [], names = ['Pump A','Pump B'];
            function show() {
                document.querySelectorAll('h3').forEach((title,i) => title.textContent = names[i]);
            }
            show();
            document.querySelectorAll('button').forEach((b,i) => b.onclick = () => sent.push(names[i]));
            </script>""")
        search = ref(await app.snapshot(), "textbox Search")
        steps = [Step("fill", search, "x")] + [Step("press", search, "Tab")] * tab
        tree = str((await app.act(steps, snapshot=True)).snapshot)
        wanted = re.search(r"heading (Pump .)", tree)
        assert wanted and (await app.act([Step("click", ref(tree, "button Start"))])).ok
        assert (await app.page.evaluate("sent") == [wanted[1]]) == tab


async def test_a_field_can_be_left_for_another_document(app: Harness) -> None:
    """Playwright cannot compare a field inside a frame of another origin with a control outside it."""
    assert (await app.act([HOME])).ok
    search = "<input aria-label=Search>"
    await app.page.route("https://frame.test/", lambda it: it.fulfill(body=search, content_type="text/html"))
    for wanted in ("link Menu", "textbox Outer"):
        await app.page.set_content("""<a href="#menu">Menu</a><input aria-label="Outer">
            <iframe src="https://frame.test/"></iframe>""")
        tree = await app.snapshot()
        entry = Step("fill", ref(tree, "textbox Search"), "x")
        at = ref(tree, wanted)
        last = Step("click", at) if wanted == "link Menu" else Step("fill", at, "7")
        done = await app.act([entry, last])
        assert done.ok, (wanted, done.error)


async def test_a_control_that_a_page_rebuilds_on_input_can_be_used(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    for target in ("role:button:Submit", "css:button"):
        await app.page.set_content("""<input aria-label="Name" oninput="form.innerHTML = form.innerHTML">
            <p id="form"><button onclick="hits++">Submit</button></p><script>var hits = 0</script>""")
        await app.snapshot()
        done = await app.act([Step("fill", "role:textbox:Name", "x"), Step("click", target)])
        assert done.ok and await app.page.evaluate("hits") == 1, (target, done.error)


DRAFT = """<input aria-label="Draft" onblur="seen.push('blur')" onchange="seen.push('change')">
    <input aria-label="Other"><script>var seen = [];
    document.onkeydown = event => { if (event.target === document.body) seen.push(event.key); };</script>"""


HOLD = """<input aria-label="Search"><p id="pane"><button>Start Pump A</button></p><button>Stop</button>
    <script>var running = false, seen = 0;
    const start = document.querySelector('p button');
    pane.onpointerdown = () => { running = true; seen++; CHANGE };
    window.addEventListener('pointerup', () => { running = false; });
    </script>"""


@pytest.mark.parametrize("change", ["start.textContent = 'Hold Pump A'", "pane.innerHTML = pane.innerHTML"])
async def test_a_button_that_runs_while_held_is_released(app: Harness, change: str) -> None:
    """The press itself changes the button, and its release must still reach the page."""
    assert (await app.act([HOME])).ok
    await app.page.set_content(HOLD.replace("CHANGE", change))
    entry = Step("fill", ref(await app.snapshot(), "textbox Search"), "x")
    tree = str((await app.act([entry], snapshot=True)).snapshot)
    pressed = await app.act([Step("click", ref(tree, "button Start Pump A"))])
    assert await app.page.evaluate("[seen, running]") == [1, False] and pressed.ok, pressed.error


async def test_a_person_can_click_while_an_agent_click_waits(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<input aria-label="Search" onblur="start.textContent = 'Start Pump B'">
        <button id="start" disabled>Start Pump A</button>
        <button onclick="stops++">Emergency stop</button><script>var stops = 0</script>""")
    entry = Step("fill", ref(await app.snapshot(), "textbox Search"), "x")
    tree = str((await app.act([entry], snapshot=True)).snapshot)
    waiting = asyncio.create_task(app.act([Step("click", ref(tree, "button Start Pump A"))]))
    await asyncio.sleep(0.5)
    assert not waiting.done()
    await app.page.get_by_role("button", name="Emergency stop").click()
    assert await app.page.evaluate("stops") == 1
    await app.page.evaluate("start.disabled = false")
    await waiting


async def test_only_an_acting_step_leaves_a_field(app: Harness) -> None:
    """Somebody else may have typed the draft, so reading, refusing and stopping must not save it."""
    assert (await app.act([HOME])).ok
    app.page.set_default_timeout(300)
    try:
        await app.page.set_content(DRAFT)
        draft = app.page.get_by_label("Draft")
        await app.snapshot()
        await draft.press_sequentially("mine")
        missing = Step("fill", "role:textbox:Missing", "x")
        for steps in ([missing], [Step("check", "role:textbox:Draft", "text=none")]):
            assert not (await app.act(steps)).ok
            await app.snapshot()
        entered = await app.act([Step("fill", "role:textbox:Draft", "ours")], snapshot=True)
        assert entered.ok
        stopped = await app.act([Step("fill", "role:textbox:Draft", "ours"), Step("press", value="Tab x")])
        assert not stopped.ok
        await app.snapshot()
        assert await app.page.evaluate("seen") == []
    finally:
        app.page.set_default_timeout(4000)


async def test_a_key_without_a_target_reaches_only_the_entered_field(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(DRAFT)
    await app.snapshot()
    assert (await app.act([Step("fill", "role:textbox:Draft", "x")], snapshot=True)).ok
    assert (await app.act([Step("press", value="y")], snapshot=True)).ok
    assert await app.page.get_by_label("Draft").input_value() == "xy"
    await app.page.evaluate("document.activeElement.remove()")
    refused = await app.act([Step("press", value="d")])
    assert refused.steps_completed == 0 and "target" in str(refused.error)
    assert "d" not in await app.page.evaluate("seen")
    assert (await app.act([Step("press", "role:textbox:Other", "d")])).ok


async def test_tab_leaves_a_custom_field_before_an_action(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        """<div id="host"></div>
        <article><h3>Pump A</h3><button>Start Pump A</button></article>
        <article><h3>Pump B</h3><button>Start Pump B</button></article><script>{
        var sent = [];
        const names = ['Pump A', 'Pump B'], all = tag => [...document.querySelectorAll(tag)];
        const closed = {mode: 'closed', delegatesFocus: true};
        host.attachShadow(closed).innerHTML = '<input aria-label="Search">';
        all('button').forEach((it, i) => it.onclick = () => sent.push(names[i]));
        document.body.firstElementChild.addEventListener('focusout', () => {
            names.reverse();
            names.forEach((name, i) => {
                all('h3')[i].textContent = name; all('button')[i].textContent = 'Start ' + name;
            });
        });
        }</script>"""
    )
    tree = await app.snapshot()
    field = re.search(r"(s\d+:e\d+) \w+ Search", long_refs(tree))
    target = field[1] if field else "css:#host"
    left = await app.act([Step("press", target, "x"), Step("press", target, "Tab")], snapshot=True)
    assert left.ok and str(left.snapshot).index("Start Pump B") < str(left.snapshot).index("Start Pump A")
    assert (await app.act([Step("click", ref(str(left.snapshot), "button Start Pump A"))])).ok
    assert await app.page.evaluate("sent") == ["Pump A"]


async def test_a_selector_does_not_follow_a_swapped_duplicate(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<input aria-label="Search" oninput="a.hidden=true; b.hidden = false">
        <article id="a">Pump A <button onclick="sent.push('A')">Start</button></article>
        <article id="b" hidden>Pump B <button onclick="sent.push('B')">Start</button></article>
        <script>var sent = []</script>""")
    await app.snapshot()
    first = Step("fill", "role:textbox:Search", "x")

    stopped = await app.act([first, Step("click", "role:button:Start")])
    assert await app.page.evaluate("sent") == []
    assert stopped.steps_completed == 1 and stopped.error


async def test_a_refused_ref_check_still_remembers_a_repeated_control(app: Harness) -> None:
    """The guard learns from the page read by the check, even though that check ends the call."""
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<input aria-label="Note">
        <div role="group" aria-label="Box"><p>Text</p></div>
        <button onclick="hits++">Save</button><script>var hits = 0</script>""")
    box = ref(await app.snapshot(), "group Box")
    save = Step("click", "role:button:Save")
    assert (await app.act([Step("fill", "role:textbox:Note", "x"), save])).ok
    await app.page.evaluate("""() => {
        document.querySelector('[role=group]').ariaLabel = 'Other';
        document.body.append(document.querySelector('button').cloneNode(true));
    }""")
    stale = await app.act([Step("wait", box)])
    assert "Stale reference (changed)" in str(stale.error)
    await app.page.evaluate("document.querySelector('button:last-of-type').remove()")
    refused = await app.act([save])
    assert "moved the records" in str(refused.error) and await app.page.evaluate("hits") == 1
    await app.snapshot()
    assert (await app.act([save])).ok


class InterruptedPage(Page):
    """A page where `event` happens during the first read of its controls after a hover."""

    def __init__(self, page: Page, event: Literal["popup", "response"]) -> None:
        super().__init__(page._impl_obj)
        self.pending: Literal["popup", "response"] | None = event

    async def aria_snapshot_json(self, **options: Any) -> list[Any]:
        tree: list[Any] = await super().aria_snapshot_json(**options)
        if self.pending and await self.evaluate("hovered"):
            event, self.pending = self.pending, None
            async with (
                self.context.expect_event("page") if event == "popup" else self.expect_response("**/401")
            ):
                await self.evaluate(
                    "event => { event === 'popup' ? open('/items/1') : fetch('/401'); }", event
                )
        return tree


@pytest.mark.parametrize(("event", "reason"), [("response", "HTTP 401"), ("popup", "Popup request")])
async def test_a_script_does_not_run_after_a_stop_during_its_ref_check(
    app: Harness, event: Literal["popup", "response"], reason: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<button onmouseenter="hovered = true">First</button>
        <div role="group" aria-label="Box"><p>Text</p></div><script>var hovered = false, ran = 0</script>""")
    live = LivePage(app.cfg, app.conn, InterruptedPage(app.page, event), count(1))
    try:
        tree = (await live.execute(Snapshot())).text
        script = Step("eval", value="() => { ran++; }", scope=ref(tree, "group Box"))
        outcome = await live.execute(Act([Step("hover", ref(tree, "button First")), script]))
        assert await app.page.evaluate("[hovered, ran]") == [True, 0]
    finally:
        await live.close()
    assert outcome.result and outcome.result.steps_completed == 1
    assert reason in str(outcome.result.error)


OPEN_LIST = """<input aria-label="Pump" role="combobox" aria-expanded="false" aria-controls="options">
    <ul id="options" role="listbox" hidden><li role="option">Pump A</li><li role="option">Pump B</li></ul>
    <button>Save</button><script>{
    var sent = [];
    const field = document.querySelector('input'), list = document.querySelector('#options');
    const open = shown => { list.hidden = !shown; field.setAttribute('aria-expanded', shown); };
    field.oninput = () => open(true); field.onclick = () => open(true); field.onblur = () => open(false);
    list.onmousedown = event => event.preventDefault();
    list.onclick = event => { sent.push(event.target.textContent); open(false); };
    document.querySelector('button').onclick = () => sent.push('Save');
    }</script>"""


async def test_an_open_list_stays_open_until_its_option_is_chosen(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(OPEN_LIST)
    entered = await app.act([Step("fill", "role:combobox:Pump", "Pump")], snapshot=True)
    option = ref(str(entered.snapshot), "option Pump B")
    chosen = await app.act([Step("click", option), Step("click", "role:button:Save")])
    assert chosen.ok and await app.page.evaluate("sent") == ["Pump B", "Save"], chosen.error


async def test_a_list_opened_after_an_entry_can_be_used_in_the_same_batch(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        '<input aria-label="Note">' + OPEN_LIST.replace("'input'", "'[role=combobox]'")
    )
    await app.snapshot()
    steps = [Step("fill", "role:textbox:Note", "x"), Step("click", "role:combobox:Pump")]
    chosen = await app.act([*steps, Step("click", "role:option:Pump B")])
    assert chosen.ok and await app.page.evaluate("sent") == ["Pump B"], chosen.error


async def test_a_name_too_long_to_save_does_not_stop_its_ref(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    name = "Go" + " long" * 80
    await app.page.set_content(f'<input aria-label="Note"><button onclick="hits = 1">{name}</button>')
    tree = await app.snapshot()
    steps = [Step("fill", ref(tree, "textbox Note"), "x"), Step("click", ref(tree, "button Go"))]
    done = await app.act(steps)
    assert done.ok and await app.page.evaluate("hits") == 1, done.error


async def test_planning_leaves_a_saved_control_unchanged(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content('<input aria-label="Search"><button data-testid="go">Renamed</button>')
    page = nav.ensure_page(app.conn, "/items/:id")
    saved = SavedLocator(page, "go", "", test_id="go", aria_role="button", aria_name="Go")
    nav.upsert_locator(app.conn, saved)
    refused = await app.act([Step("fill", "role:textbox:Search", "x"), Step("click", "go")])
    assert refused.steps_completed == 0
    assert nav.can_repair(app.conn, saved)


async def test_a_cancelled_entry_still_needs_a_snapshot(app: Harness) -> None:
    refs = await entry_form(app)
    entry = app.page.frames[-1].get_by_label("Start")
    await entry.evaluate("""el => { el.oninput = () => {
        console.info('stalled');
        for (const end = performance.now() + 500; performance.now() < end;);
    }; }""")
    async with app.page.expect_console_message(lambda message: message.text == "stalled"):
        call = asyncio.create_task(app.act([Step("fill", refs["Start"], "9")]))
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    refused = await app.act([Step("press", value="Enter")])
    assert refused.steps_completed == 0 and "fresh Snapshot" in str(refused.error)


async def test_an_entry_after_a_visit_checks_the_page_it_reached(app: Harness) -> None:
    fill, choose = Step("fill", "css:#note", "x"), Step("select", "css:#region", "B")
    assert (await app.act([HOME, fill, choose])).ok
    await app.snapshot()
    refused = await app.act([HOME, fill, Step("click", "css:body")])
    assert refused.steps_completed == 1 and "fresh Snapshot" in str(refused.error)
    assert await app.page.locator("#note").input_value() == ""


async def test_recycled_nested_row_cannot_reuse_an_unscoped_intent(app: Harness) -> None:
    await home_snapshot(app)
    frame = app.page.frames[-1]
    await frame.set_content("""
        <table><tr><td>Order A</td><td><button id="slot" onclick="hits++">Edit</button></td></tr></table>
        <script>let hits=0</script>""")
    edit = ref(await app.snapshot(), "button Edit")
    selected = await app.act([Step("click", edit)])
    assert selected.ok and not selected.cache
    page = nav.ensure_page(app.conn, "/items/:id")
    nav.upsert_locator(
        app.conn,
        SavedLocator(
            page,
            "edit",
            "#form >> iframe[name=details]",
            aria_role="button",
            aria_name="Edit",
            stable_selector="#slot",
        ),
    )
    await frame.evaluate("document.querySelector('td').textContent='Order B'")
    for step in (Step("click", "edit"), Step("click", edit), Step("check", "edit", "visible")):
        result = await app.act([step])
        assert not result.ok and result.steps_completed == 0
    assert await frame.evaluate("hits") == 1


async def test_glacier_recycled_row(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <div role="grid" style="overflow:auto;height:60px" onscroll="crystal.textContent='Flurry'">
    <div role="row"><div role="columnheader">Condition</div></div>
    <div role="row"><div role="gridcell" id="crystal">Clear</div>
    <input type="checkbox" aria-label="Activate"></div><div style="height:300px"></div></div>""")
    tree = await app.snapshot()
    target = ref(tree, "checkbox Activate")
    await app.page.get_by_role("grid").evaluate("node=>node.scrollTop=10")
    await app.page.get_by_text("Flurry").wait_for()
    result = await app.act([Step("click", target)])
    assert "Stale reference" in str(result.error) and result.steps_completed == 0
    assert not await app.page.get_by_role("checkbox").is_checked()
