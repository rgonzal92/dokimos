import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from itertools import count
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import msgspec
import pytest
import pytest_asyncio
from playwright.async_api import ElementHandle, Error, Locator, Page

from browser_harness import HOME, Harness, frame_scopes, long_refs, ref
from browser_harness import app as app
from browser_harness import browser as browser
from browser_harness import empty_database as empty_database
from dokimos.browser.session import LivePage
from dokimos.core.models import Act, StepResult
from dokimos.core.models import Locator as SavedLocator
from dokimos.core.models import MacroStep as Step
from dokimos.store import navigation as nav
from synthetic_app import snapshot_id_of

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def test_validation_cannot_prove_retention(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Duration" type=number onblur="check(this)">
        <input aria-label="Date" type=date onblur="this.value='2027-02-03'">
        <div role="textbox" aria-label="Units" contenteditable></div>
        <input type=checkbox checked aria-label="Calendar">
        <p>Checked</p><output></output>
        <script>
        function check(el) {
          if (window.replaceInput) el.value=7;
          window.retained=el.value==='0';
          document.querySelector('p').textContent='Checked';
        }
        </script>
    """)
    evidence = []
    for replace in (False, True):
        await app.page.evaluate("flag=>window.replaceInput=flag", replace)
        result = await app.act(
            [
                Step("fill", "css:[type=number]", "0"),
                Step("press", "css:[type=number]", "Tab"),
                Step("fill", "css:[type=date]", "2026-01-01"),
                Step("press", "css:[type=date]", "Tab"),
            ],
            screenshot=True,
        )
        assert result.ok and result.screenshot_path and not result.eval_results
        assert await app.page.evaluate("retained") is not replace  # Fixture oracle only.
        tree = re.sub(r"(?m)^( *)(?:f\d+)?e\d+", r"\1ref", (await app.snapshot()).partition("\n")[2])
        assert "Checked" in tree and "Calendar [checked=True]" in tree
        assert not re.search(r"202[67]|\b[07]\b", tree)
        evidence.append((tree, result.evidence))
    assert evidence[0] == evidence[1]
    await app.page.evaluate("document.querySelector('output').textContent='Duration preview: 7'")
    assert "Duration preview: 7" in await app.snapshot()


async def test_matching_labels_do_not_identify_the_edited_field(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        """<iframe name="shell" srcdoc="<iframe name='left'></iframe><iframe name='right'></iframe>">
        </iframe>"""
    )
    left, right = app.page.frame(name="left"), app.page.frame(name="right")
    assert left and right
    for frame in (left, right):
        await frame.set_content("""
            <input type=number aria-label="Duration" oninput="writes++" onblur="finish(this)">
            <output>Idle</output>
            <script>
              let writes=0, blurs=0;
              function finish(field) {
                blurs++;
                const marker=document.querySelector('output');
                marker.textContent='Busy';
                requestAnimationFrame(() => {
                  if (window.name==='right') field.value='8071029';
                  marker.textContent='Ready';
                });
              }
            </script>""")
    tree = await app.snapshot()
    assert "Cached (effects unknown):" not in tree
    targets = re.findall(r"(s\d+:f\d+e\d+) spinbutton Duration", long_refs(tree))
    assert len(targets) == 2 and targets[0] != targets[1]
    result = await app.act([Step("fill", targets[1], "8050321")])
    assert result.ok and result.steps_completed == 1 and not result.eval_results
    # Only the disposable fixture observes the value after the focus change.
    await right.locator("input").blur()
    await right.get_by_text("Ready").wait_for()
    state = "[writes, blurs, document.querySelector('input').value]"
    assert await left.evaluate(state) == [0, 0, ""]
    assert await right.evaluate(state) == [1, 1, "8071029"]
    evidence = await app.snapshot()
    assert "Ready" in evidence
    assert all(value not in evidence + str(result) for value in ("8050321", "8071029"))


@pytest_asyncio.fixture(loop_scope="module")
async def numbers(app: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    config = Path(".dokimos/config.toml")
    config.write_text(f"""[app]
base_url = "{app.cfg.app.base_url}"
[field_state]
route = "/items/1"
frame_origin = "{app.cfg.app.base_url}"
group = "form"
row = "item"
position = 2
field = "amount"
error_slot = "error"
""")
    config.chmod(0o600)
    assert (await app.act([HOME])).ok
    await app.page.set_content("<iframe></iframe>")
    await app.page.frames[-1].set_content("<iframe></iframe>")
    await app.page.frames[-1].set_content("""
        <form data-testid="form">
          <div data-testid="item"><input data-testid="amount" type=number aria-label="Amount"></div>
          <div data-testid="item"><input data-testid="amount" type=number aria-label="Amount"
            min="1734" max="9817" value="5273" required aria-invalid="false"></div>
          <div id="error" style="height: 20px" data-testid="error">hidden-sentinel</div>
        </form>
        <script>
          window.field=document.querySelectorAll('input')[1];
          window.slot=document.querySelector('#error');
          field.focus();
          window.edits=0;
          for (const e of ['blur','input','change','submit','click','keydown'])
            document.addEventListener(e,()=>window.edits++,true);
        </script>
    """)
    return app


async def number_ref(app: Harness) -> str:
    tree = await app.snapshot(find="Amount")
    assert "5273" not in tree.partition("\n")[2]
    return str(re.findall(r"(s\d+:f\d+e\d+) spinbutton Amount", long_refs(tree))[1])


async def count_frame_scans(app: Harness) -> None:
    """Each search for the configured group reads the frame's origin once."""
    await app.page.frames[-1].evaluate("""() => {
        const origin = self.origin;
        window.scans = 0;
        Object.defineProperty(self, 'origin', {configurable: true, get: () => (window.scans++, origin)});
    }""")


@pytest.mark.parametrize("checkpoint", [False, True])
async def test_field_ref_survives_control_verification(
    numbers: Harness, capsys: pytest.CaptureFixture[str], checkpoint: bool
) -> None:
    from report_helpers import issue, record, start

    await numbers.page.set_content("""
        <button data-testid="open">Open</button>
        <form data-testid="form">
          <div data-testid="item"></div>
          <div data-testid="item"><input data-testid="amount" type=number aria-label="Amount"></div>
        </form>
    """)
    read = Step("field_state", ref(await numbers.snapshot(), "spinbutton Amount"))
    if checkpoint:
        assert record(start("run")) == 0
        check = Step("check", "role:button:Open", "visible")
        assert (await numbers.act([check], run_id=issue(capsys), screenshot=True)).ok
    else:
        page = nav.ensure_page(numbers.conn, "/items/:id")
        nav.upsert_locator(numbers.conn, SavedLocator(page, "open", test_id="open"), source=True)
        assert (await numbers.act([Step("wait", "open")])).ok
    assert (await numbers.act([read])).ok


async def test_field_observation(numbers: Harness) -> None:
    from dokimos.core.models import FieldState

    target = await number_ref(numbers)
    before = numbers.conn.execute("PRAGMA data_version").fetchone()[0]
    frame = numbers.page.frames[-1]
    await frame.evaluate("""() => {
        console.error('hidden-sentinel');
        setTimeout(()=>slot.replaceChildren(),600)
    }""")
    await count_frame_scans(numbers)
    result = await numbers.act([Step("field_state", target)])
    assert 0 < await frame.evaluate("scans") <= 3
    assert result.ok and result.steps_completed == 1
    assert result.field_state == FieldState(
        "number", True, True, True, True, True, "false", "visible", "inactive"
    )
    assert result.evidence and result.evidence["console"] == 0 and result.evidence["unassigned_console"] == 1
    assert not result.errors_observed and not result.current_url and not result.screenshot_path
    assert not any(s in str(result) for s in ["5273", "1734", "9817", "hidden-sentinel"])
    assert await frame.evaluate("edits") == 0
    assert numbers.conn.execute("PRAGMA data_version").fetchone()[0] == before
    assert not list(Path(".dokimos").glob("runs/*"))


@pytest.mark.parametrize(
    ("flag", "expected"), [("True", "true"), ("FALSE", "false"), ("grammar", "other"), (None, "absent")]
)
async def test_aria_invalid_field_state(numbers: Harness, flag: str | None, expected: str) -> None:
    from dokimos.core.models import FieldState

    await numbers.page.frames[-1].evaluate("flag => { slot.remove(); field.ariaInvalid = flag; }", flag)
    result = await numbers.act([Step("field_state", await number_ref(numbers))])
    assert result.ok and isinstance(result.field_state, FieldState)
    assert result.field_state.aria_invalid == expected


async def test_field_401_before_and_during_observation(numbers: Harness) -> None:
    read = Step("field_state", await number_ref(numbers))
    await numbers.page.evaluate("fetch('/401').then(() => null)")
    before = await numbers.act([read])
    assert not before.ok and before.error and "Sign-in verified" in before.error
    assert before.field_state is msgspec.UNSET and before.evidence is None

    await numbers.page.frames[-1].evaluate("""() => {
        const raf = window.requestAnimationFrame;
        window.requestAnimationFrame = callback => {
            window.requestAnimationFrame = raf;
            top.fetch('/401').then(() => raf(callback));
        };
    }""")
    during = await numbers.act([read])
    assert not during.ok and during.error == before.error and during.steps_completed == 0
    assert during.field_state is msgspec.UNSET and not during.screenshot_path
    assert during.evidence and during.evidence["http"] == during.evidence["unassigned_http"] == 1


async def test_field_no_slot_and_controls(numbers: Harness) -> None:
    from dokimos.core.models import FieldState

    frame = numbers.page.frames[-1]
    await frame.evaluate("slot.remove()")
    target = await number_ref(numbers)
    read = Step("field_state", target)
    for batch in ([HOME, read], [read, HOME], [Step("field_state", target, "private")]):
        assert not (await numbers.act(batch)).ok
    assert not (await numbers.act([read], screenshot=True)).ok
    result = await numbers.act([read])
    assert result.ok and isinstance(result.field_state, FieldState)
    assert result.field_state.group_start == result.field_state.group_end == "unknown"
    assert not (await numbers.act([Step("field_state", "remembered")])).ok
    assert not list(Path(".dokimos").glob("runs/*"))


async def test_report_cannot_capture_field_state(
    numbers: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert record(start("run")) == 0
    first = issue(capsys)
    read = Step("field_state", await number_ref(numbers))
    denied = await numbers.act([read], run_id=first, screenshot=True)
    assert not denied.ok and not denied.screenshot_path
    token = issue(capsys, attempt=2)
    result = await numbers.act([read], run_id=token)
    assert result.ok and not result.screenshot_path
    claim = dict(
        kind="assessment",
        case="C0",
        attempt=2,
        batch=token,
        actual="Field visible",
        decisive=True,
        conclusion="match",
    )
    assert record(claim) == 0 and main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "## C0 BLOCKED" in report and "0 captures" in report and "hidden-sentinel" not in report
    assert not list(Path(".dokimos/runs/trial").glob("*.png"))


async def test_unlisted_field_or_frame_allows_fresh_read(
    numbers: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from report_helpers import issue, record, start

    assert record(start("run")) == 0
    batch = issue(capsys)
    journal = Path(".dokimos/runs/trial/report.jsonl")
    written = journal.read_bytes()
    for token in ("f1", "e999"):
        sid = snapshot_id_of(await numbers.snapshot())
        failed = await numbers.act([Step("field_state", token)], snapshot_id=sid, run_id=batch)
        assert not failed.ok and failed.steps_completed == 0 and not failed.screenshot_path
        assert "same batch ID" in str(failed.error) and journal.read_bytes() == written
    assert (await numbers.act([Step("field_state", await number_ref(numbers))], run_id=batch)).ok


async def test_field_pin_drift_and_ambiguity(numbers: Harness) -> None:
    frame = numbers.page.frames[-1]
    for mutation in (
        "field.replaceWith(field.cloneNode())",
        "field.parentNode.before(field.parentNode.cloneNode(true))",
        "field.parentNode.after(document.querySelector('[data-testid=item]'))",
        "field.name='credit-card'",
        "field.type='text'",
        "field.hidden=true",
        "field.parentNode.append(field)",
        "document.body.append(document.querySelector('form').cloneNode(true))",
        "document.body.appendChild(document.createElement('div')).attachShadow({mode:'open'})"
        ".append(document.querySelector('form').cloneNode(true))",
    ):
        html = await frame.content()
        target = await number_ref(numbers)
        await frame.evaluate(mutation)
        result = await numbers.act([Step("field_state", target)])
        assert not result.ok and "unknown" in str(result.error) and not result.screenshot_path
        await frame.set_content(
            html.replace("const field=", "var field=").replace("const slot=", "var slot=")
        )
    await numbers.page.evaluate("""() => {
        const other = document.createElement('section');
        other.dataset.testid = 'form';
        document.body.append(other);
    }""")
    assert not (await numbers.act([Step("field_state", await number_ref(numbers))])).ok


async def test_field_delivery(numbers: Harness) -> None:
    frame = numbers.page.frames[-1]
    await frame.evaluate("slot.remove()")
    page_id = nav.ensure_page(numbers.conn, "/items/:id")
    nav.upsert_locator(numbers.conn, SavedLocator(page_id, "sample", test_id="sample"))
    known_raw = (await number_ref(numbers)).partition(":")[2]
    for query in (None, "Amount"):
        await count_frame_scans(numbers)
        first = await numbers.snapshot(max_lines=1, find=query)
        # Capture scans once. A slice without a spinbutton Ref needs no second scan.
        assert await frame.evaluate("scans") == 1
        gen = first.split("next=")[1].split(":")[0]
        assert not (await numbers.act([Step("field_state", f"{gen}:{known_raw}")])).ok
        tree = await numbers.snapshot(max_lines=1, find=query)
        part = tree
        while "next=" in part:
            cursor = part.split("next=")[1].split()[0]
            part = await numbers.snapshot(max_lines=1, cursor=cursor)
            tree += "\n" + part
        sid = snapshot_id_of(tree)
        target = re.findall(r"(?m)^ *(f\d+e\d+) spinbutton Amount", tree)[1]
        assert (await numbers.act([Step("field_state", target)], snapshot_id=sid)).ok
        await numbers.snapshot()
        assert not (await numbers.act([Step("field_state", target)], snapshot_id=sid)).ok
    for _ in range(6):
        await numbers.snapshot()
    await numbers.close()


async def test_field_group_states(numbers: Harness) -> None:
    from dokimos.core.models import FieldState

    frame = numbers.page.frames[-1]
    target = await number_ref(numbers)
    await frame.evaluate("slot.replaceChildren(); setTimeout(()=>slot.innerText='next', 4000)")
    result = await numbers.act([Step("field_state", target)])
    assert isinstance(result.field_state, FieldState)
    assert result.field_state.group_start == result.field_state.group_end == "inactive"
    await frame.evaluate("""() => {
        slot.innerText='synthetic';
        window.alternate = () => {
            slot.hidden=!slot.hidden;
            window.timer=requestAnimationFrame(alternate);
        };
        alternate();
    }""")
    result = await numbers.act([Step("field_state", target)])
    assert isinstance(result.field_state, FieldState) and result.field_state.group_end == "unknown"
    await frame.evaluate("cancelAnimationFrame(timer); slot.replaceWith(slot.cloneNode(true))")
    result = await numbers.act([Step("field_state", target)])
    assert isinstance(result.field_state, FieldState) and result.field_state.group_end == "unknown"
    Path(".dokimos/config.toml").chmod(0o644)
    assert not (await numbers.act([Step("field_state", target)])).ok


async def test_field_fast_change_and_timeout(numbers: Harness) -> None:
    from dokimos.core.models import FieldState

    frame = numbers.page.frames[-1]
    read = Step("field_state", await number_ref(numbers))
    await frame.evaluate("setTimeout(()=>slot.hidden=true,20)")
    result = await numbers.act([read])
    assert isinstance(result.field_state, FieldState) and result.field_state.group_end == "inactive"
    await frame.evaluate("window.requestAnimationFrame = () => 1")
    unknown = await numbers.act([read])
    assert not unknown.ok and "unknown" in str(unknown.error) and not unknown.screenshot_path


@pytest.mark.parametrize(
    "control",
    [
        '<div role="checkbox" aria-checked="mixed">All</div>',
        '<div role="checkbox" aria-checked="MiXeD">All</div>',
        '<div role="checkbox\t" aria-checked="mixed">All</div>',
        '<input type="checkbox" aria-label="All">',
        '<input type="checkbox" aria-label="All" checked>',
    ],
)
async def test_mixed_checkbox_rejects_binary_checks(app: Harness, control: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(control + '<button onclick="window.saved=true">Save</button>')
    await app.page.evaluate("document.querySelectorAll('input').forEach(el => el.indeterminate = true)")
    snapshot = await app.snapshot()
    assert "checkbox All [checked=mixed]" in snapshot
    for target in ("role:checkbox:All", ref(snapshot, "checkbox All")):
        for value in ("unchecked", "checked"):
            result = await app.act([Step("check", target, value), Step("click", "text:Save")])
            assert not result.ok and result.check_failed is True and not result.steps_completed
            assert not await app.page.evaluate("window.saved")


@pytest.mark.parametrize(
    ("role", "checked", "expected"),
    [("checkbox\n", "true", "checked"), ("unknown checkbox\t", "false", "unchecked")],
)
async def test_binary_checks_allow_whitespace_in_role(
    app: Harness, role: str, checked: str, expected: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f'<div role="{role}" aria-checked="{checked}">All</div>')
    snapshot = await app.snapshot()
    for target in (ref(snapshot, "checkbox All"), "role:checkbox:All"):
        result = await app.act([Step("check", target, expected)])
        assert result.ok, result.error


@pytest.mark.parametrize(
    "role",
    ["mark checkbox", pytest.param("checkbox " + "x" * 2048, id="oversized")],
)
async def test_binary_checks_reject_noncheckable_or_oversized_roles(app: Harness, role: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f'<div role="{role}" aria-checked="true">All</div>')
    result = await app.act([Step("check", "css:div", "checked")])
    assert result.error and "unavailable" in result.error


async def test_binary_checks_require_a_checkable_control(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <label><input type=checkbox checked>All</label>
        <div role=checkbox aria-checked=False>Some</div>
        <button role=switch aria-checked=TRUE>Alerts</button>
        <button aria-checked=false>Save</button>
    """)
    snapshot = await app.snapshot()
    for target, state in [
        (ref(snapshot, "checkbox All"), "checked"),
        ("css:label", "checked"),
        ("role:checkbox:Some", "unchecked"),
        ("role:switch:Alerts", "checked"),
    ]:
        assert (await app.act([Step("check", target, state)])).ok
    await app.page.evaluate("""() => {
        document.querySelector('input').checked = false;
        document.querySelector('[role=checkbox]').ariaChecked = 'true';
    }""")
    changed = [
        Step("check", "role:checkbox:All", "unchecked"),
        Step("check", ref(snapshot, "checkbox Some"), "checked"),
    ]
    assert (await app.act(changed)).ok
    unavailable = await app.act([Step("check", "role:button:Save", "unchecked")])
    assert unavailable.error and "unavailable" in unavailable.error


@pytest.mark.parametrize(
    ("markup", "screenshot"),
    [
        ("<input inert>", False),
        ("<fieldset inert><input></fieldset>", True),
        ("<div inert><template shadowrootmode=open><input></template></div>", True),
        ("<div inert><template shadowrootmode=open><input style=interactivity:auto></template></div>", True),
    ],
)
async def test_inert_field_fails_editable_before_save(app: Harness, markup: str, screenshot: bool) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(markup + '<button onclick="window.saved=true">Save</button>')
    field = app.page.locator("input")
    steps = [Step("check", "css:input", "editable"), Step("click", "role:button:Save")]
    await field.press("b")
    assert await field.input_value() == ""
    result = await app.act(steps, screenshot=screenshot)
    assert result.check_failed is True and not result.steps_completed
    assert not await app.page.evaluate("window.saved")

    await app.page.locator("[inert]").evaluate("el => el.inert = false")
    await field.press("b")
    assert await field.input_value() == "b"
    assert (await app.act(steps, screenshot=screenshot)).ok
    assert await app.page.evaluate("window.saved")


async def test_modal_field_can_escape_an_inert_ancestor(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input id="background"><div inert><dialog><input id="foreground">
        <button onclick="window.saved=true">Save</button></dialog></div>
    """)
    await app.page.locator("dialog").evaluate("el => el.showModal()")
    background = Step("check", "css:#background", "editable")
    result = await app.act([background, Step("click", "role:button:Save")])
    assert result.check_failed is True and not result.steps_completed
    assert not await app.page.evaluate("window.saved")
    field = app.page.locator("#foreground")
    await field.press("b")
    assert await field.input_value() == "b"
    assert (await app.act([Step("check", "css:#foreground", "editable")])).ok
    await app.page.locator("dialog").evaluate("el => el.close()")
    assert (await app.act([background])).ok


@pytest.mark.parametrize(
    ("attributes", "key"),
    [("type=checkbox", "Space"), ("type=range value=3 max=5", "ArrowRight")],
)
async def test_readonly_rejects_changeable_inputs(app: Harness, attributes: str, key: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f'<input {attributes} readonly oninput="window.edited=true">')
    result = await app.act([Step("check", "css:input", "readonly")], screenshot=True)
    assert result.check_failed is True
    assert not await app.page.evaluate("window.edited")
    await app.page.locator("input").press(key)
    assert await app.page.evaluate("window.edited")


@pytest.mark.parametrize(
    ("field", "readonly"),
    [
        ("<input aria-readonly=true>", False),
        ("<input readonly>", True),
        ("<input type=number readonly>", True),
        ("<textarea readonly></textarea>", True),
    ],
)
async def test_readonly_and_editable_are_exclusive(app: Harness, field: str, readonly: bool) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f'<form oninput="window.edited=true">{field}</form>')
    target = "css:form > *"
    fixed = await app.act([Step("check", target, "readonly")])
    editable = await app.act([Step("check", target, "editable")])
    assert fixed.ok is readonly
    assert editable.ok is not readonly
    assert not await app.page.evaluate("window.edited")
    await app.page.locator("form > *").press("1")
    assert bool(await app.page.evaluate("window.edited")) is not readonly


@pytest.mark.parametrize("run", ["local", "trial"])
async def test_issued_batches_keep_fill_evidence(
    app: Harness, capsys: pytest.CaptureFixture[str], run: str
) -> None:
    from dokimos.core.report import read_report
    from report_helpers import issue, record, start

    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input id="city" aria-label="City" required pattern="[0-9]+" oninput="writes++">
        <script>let writes = 0</script>
    """)
    assert record(start("run", "/items/:id"), run) == 0
    first = issue(capsys, run=run, expected="City keeps the entry and flags it as invalid")
    filled = await app.act([Step("fill", "css:#city", "Bristol")], first)
    assert filled.ok, filled.error
    key = dict(case="C0", attempt=1)
    assert record(dict(kind="batch", **key, revision="abc", record="item1"), run) == 0
    second = capsys.readouterr().out.strip()
    checks = [Step("check", "css:#city", state) for state in ("retained", "invalid")]
    result = await app.act(checks, second, screenshot=True)
    assert result.ok and result.screenshot_path, result.error
    assert await app.page.evaluate("writes") == 1
    claim = dict(kind="assessment", **key, batch=second, actual="Kept and invalid")
    assert record(claim | dict(decisive=True, conclusion="match"), run) == 0
    report = read_report(run).text
    assert "## C0 PASS" in report
    assert "Bristol" not in str(filled) + str(result) + report


@pytest.mark.parametrize(
    ("source", "destination"),
    [(None, None), (None, "local"), ("local", None), (None, "trial"), ("trial", None), ("local", "trial")],
)
async def test_fill_checks_cannot_borrow_evidence(
    app: Harness, capsys: pytest.CaptureFixture[str], source: str | None, destination: str | None
) -> None:
    """Plain calls use the same name as the report, or the default when neither call is recorded."""
    from dokimos.core.report import finish_run
    from report_helpers import issue, record, start

    def batch(run: str | None) -> str:
        if run is None:
            return source or destination or "local"
        assert record(start("run", "/items/:id"), run) == 0
        return issue(capsys, run=run)

    assert (await app.act([HOME, Step("fill", "css:#note", "Bristol")], batch(source))).ok
    if source and destination:
        finish_run(source)
    result = await app.act([Step("check", "css:#note", "retained")], batch(destination))
    assert "unavailable" in str(result.error)
    assert "Bristol" not in str(result)


@pytest.mark.parametrize("boundary", ["reload", "reset", "close"])
async def test_recorded_fill_expires_with_the_document(
    app: Harness, capsys: pytest.CaptureFixture[str], boundary: str
) -> None:
    from report_helpers import issue, record, start

    assert record(start("run", "/items/:id"), "local") == 0
    first = issue(capsys, run="local")
    check = Step("check", "css:#note", "retained")
    assert (await app.act([HOME, Step("fill", "css:#note", "Bristol"), check], first)).ok
    if boundary == "close":
        await app.close()
    if boundary != "reload":
        await app.reset(reload_auth=False)
    batch = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")
    assert record(batch, "local") == 0
    navigate = Step("reload") if boundary == "reload" else HOME
    result = await app.act([navigate, check], capsys.readouterr().out.strip())
    assert result.steps_completed == 1 and "unavailable" in str(result.error)


@pytest.mark.parametrize(("flag", "invalid"), [("false", False), ("False", False), ("TRUE", True)])
async def test_aria_validity_after_fill(app: Harness, flag: str, invalid: bool) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f'<input id="city" aria-label="City" aria-invalid="{flag}">')
    target, run = "css:#city", "city-check"
    assert (await app.act([Step("fill", target, "Bristol")], run_id=run)).ok
    snapshot = await app.snapshot()
    assert ("[invalid=True]" in snapshot) is invalid
    valid_check = await app.act([Step("check", target, "valid")], run_id=run)
    invalid_check = await app.act([Step("check", target, "invalid")], run_id=run)
    assert (valid_check.ok, invalid_check.ok) == (not invalid, invalid)
    assert (valid_check if invalid else invalid_check).check_failed is True
    assert "Bristol" not in snapshot + str(valid_check) + str(invalid_check)


async def test_fill_checks_follow_the_exact_control(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input id="limit" aria-label="Limit" type="number" min="0" max="10" aria-invalid="False"
            onblur="if (+this.value > 10) this.value = '10'">
        <input id="fixed" readonly aria-invalid="true">
        <input id="password" aria-label="Password" type="password">
        <button>Blur</button>
    """)
    assert "[invalid=True]" in await app.snapshot()

    def check(target: str, state: str) -> Step:
        return Step("check", "css:#" + target, state)

    untouched = await app.act([check("limit", "valid")])
    assert untouched.error and "unavailable" in untouched.error
    assert (await app.act([check("fixed", "readonly"), check("limit", "editable")])).ok

    run = "test-fill"
    result = await app.act(
        [
            Step("fill", "css:#limit", "15"),
            check("limit", "invalid"),
            Step("click", "role:button:Blur"),
            check("limit", "valid"),
            check("limit", "retained"),
        ],
        run_id=run,
    )
    assert result.check_failed and result.error == "UI check failed (retained)."
    assert (await app.act([check("limit", "valid")], run_id=run)).ok
    unavailable = await app.act([check("limit", "valid")], run_id="new-run")
    assert unavailable.error and "unavailable" in unavailable.error

    await app.act([Step("fill", "role:spinbutton:Limit", "7")], run_id=run)
    await app.page.locator("#limit").evaluate("el => el.replaceWith(el.cloneNode())")
    remounted = await app.act([check("limit", "retained")], run_id=run)
    assert remounted.error and "unavailable" in remounted.error
    sensitive = await app.act(
        [Step("fill", "role:textbox:Password", "example"), check("password", "retained")]
    )
    assert sensitive.error and "unavailable" in sensitive.error and "example" not in str(sensitive)


@pytest.mark.parametrize("stale", [False, True])
async def test_fill_checks_keep_latest_result_across_frames(app: Harness, stale: bool) -> None:
    """Both fields match the same selector, so only the element itself tells their fills apart."""
    assert (await app.act([HOME])).ok
    run = "fills"
    if stale:
        await app.page.set_content('<input id="note">')
        assert (await app.act([Step("fill", "css:#note", "first")], run_id=run)).ok
        await app.page.reload()
    await app.page.set_content(
        '<main><input id="note" aria-label="Note"></main>'
        '<iframe srcdoc="<input id=note aria-label=Other>"></iframe>'
    )
    await app.page.frame_locator("iframe").locator("#note").wait_for()

    async def scopes() -> tuple[str, str]:
        tree = await app.snapshot()
        return ref(tree, "main"), frame_scopes(tree)[0]

    main, nested = await scopes()

    def fill(scope: str, value: str) -> Step:
        return Step("fill", "css:#note", value, scope=scope)

    async def check(scope: str, state: str = "retained") -> StepResult:
        return await app.act([Step("check", "css:#note", state, scope=scope)], run_id=run)

    field = app.page.locator("#note")
    if stale:
        await field.fill("first")
        assert "unavailable" in str((await check(main)).error)
    filled = await app.act([fill(main, "first"), fill(nested, "other"), fill(main, "second")], run_id=run)
    assert filled.ok, filled.error
    await field.fill("first")
    assert (await check(main)).check_failed is True
    main, nested = await scopes()
    assert (await app.act([fill(nested, "another")], run_id=run)).ok
    assert (await check(nested)).ok
    assert (await check(main)).check_failed is True
    await field.evaluate("""el => Object.defineProperty(el, 'value', {
        configurable: true, get() { delete this.value; throw Error(); }
    })""")
    assert (await check(main)).ok
    await field.evaluate("el => el.setAttribute('data-private', '')")
    private = await check(main, "valid")
    assert "unavailable" in str(private.error) and private.check_failed is msgspec.UNSET


class HeldPage(Page):
    """Hand out one prepared control for each CSS selector, to watch or break how it is held."""

    def __init__(self, page: Page, **controls: Locator) -> None:
        super().__init__(page._impl_obj)
        self.controls = controls

    def locator(self, selector: str, **options: Any) -> Locator:
        return self.controls.get(selector.removeprefix("#")) or super().locator(selector, **options)


@asynccontextmanager
async def held(app: Harness, **controls: Locator) -> AsyncIterator[Callable[..., Awaitable[StepResult]]]:
    live = LivePage(app.cfg, app.conn, HeldPage(app.page, **controls), count(1))

    async def act(*steps: Step) -> StepResult:
        outcome = await live.execute(Act(list(steps), "held"))
        assert outcome.result
        return outcome.result

    try:
        yield act
    finally:
        await live.close()


async def test_fill_and_check_survive_disposal_error(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content('<input id="note">')
    field = app.page.locator("#note")
    element = await field.element_handle()
    disposal = AsyncMock(side_effect=Error("unloaded"))
    target = Mock(spec=Locator, wraps=field)
    target.element_handle.return_value = Mock(spec=ElementHandle, wraps=element, dispose=disposal)
    try:
        async with held(app, note=target) as act:
            result = await act(Step("fill", "css:#note", "value"), Step("check", "css:#note", "retained"))
        assert result.ok and result.steps_completed == 2, result.error
        assert disposal.await_count == 2 and await field.input_value() == "value"
    finally:
        await element.dispose()


async def test_missing_fill_check_resolves_once(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content('<input id="note" aria-label="Note">')
    absent, note = (Mock(spec=Locator, wraps=app.page.locator(css)) for css in ("#absent", "#note"))
    async with held(app, absent=absent, note=note) as act:
        never_filled = await act(Step("check", "css:#absent", "retained"))
        assert "unavailable" in str(never_filled.error) and absent.element_handle.await_count == 0
        filled = await act(*[Step("fill", "css:#note", "value")] * 20)
        assert filled.ok, filled.error
        await app.page.evaluate("document.querySelector('#note').remove()")
        note.element_handle.reset_mock()
        removed = await act(Step("check", "css:#note", "retained"))
        assert "unavailable" in str(removed.error)
        note.element_handle.assert_awaited_once_with(timeout=500)
