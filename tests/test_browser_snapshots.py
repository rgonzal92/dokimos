import asyncio
import base64
import re
from itertools import count
from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock, Mock

import msgspec
import pytest
from playwright.async_api import (
    Locator,
    Page,
    Route,
)

from browser_harness import HOME, Harness, frame_scopes, long_refs, ref
from browser_harness import app as app
from browser_harness import browser as browser
from browser_harness import empty_database as empty_database
from dokimos.browser.monitors import Monitor
from dokimos.browser.session import LivePage
from dokimos.core.models import Act, Snapshot
from dokimos.core.models import Locator as SavedLocator
from dokimos.core.models import MacroStep as Step
from dokimos.store import navigation as nav
from synthetic_app import snapshot_id_of

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def test_snapshots_actions_and_storage(app: Harness) -> None:
    result = await app.act(
        [
            HOME,
            Step("fill", "css:#note", "example"),
            Step("select", "css:#region", "B"),
            Step("press", "css:#region", "Tab"),
            Step("wait", "text:Sample"),
        ],
        screenshot=True,
    )
    assert result.ok and result.steps_completed == 5 and result.screenshot_path
    snapshot = await app.snapshot()
    assert "hidden" not in snapshot and "example" not in snapshot
    assert snapshot.count("</untrusted_evidence>") == 1
    inside = await app.snapshot(ref(snapshot, "button Open"))
    assert "Open" in inside and "Submit" not in inside
    assert not (await app.act([Step("wait", "testid:v1", scope="f1")])).ok
    frame = frame_scopes(await app.snapshot())[0]
    assert (await app.act([Step("wait", "testid:v1", scope=frame)])).ok
    result = await app.act([Step("eval", value="({password:'hidden', choice:region.value})")])
    assert "hidden" not in result.eval_results[0] and '"B"' in result.eval_results[0]
    await app.act([Step("goto", "/long")])
    with pytest.raises(ValueError, match="Stale reference"):
        await app.snapshot(ref(snapshot, "button Open"))
    output = await app.snapshot()
    assert len(output.splitlines()[2:-1]) == 55 and "pass scope=" not in output
    assert "main Choices" in output.splitlines()[2] and "next=" in output
    assert len((await app.snapshot(max_lines=3)).splitlines()[2:-1]) == 3


@pytest.mark.parametrize("op", ["check", "wait"])
async def test_checkpoint_shows_the_whole_nested_comparison(
    app: Harness, op: Literal["check", "wait"]
) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_viewport_size({"width": 1280, "height": 720})
    await page.set_content("""
        <header style="position:sticky;top:0;height:96px;background:black"></header>
        <iframe width=1100 height=420 style="margin-block:1000px"></iframe>
    """)
    outer = page.frame_locator("iframe")
    await outer.locator("body").evaluate("""el => el.innerHTML =
        '<iframe width=800 height=260 style="margin-block:600px"></iframe>'""")
    inner = outer.frame_locator("iframe")
    await inner.locator("body").evaluate("""el => el.innerHTML = `
        <header style="position:sticky;top:0;height:32px;background:red"></header>
        <div role="table" aria-label="Comparison"
            style="margin-block:500px;background:lime;width:640px;height:180px">
            <input value="private" style="width:120px;height:24px;box-sizing:border-box;border-radius:0">
        </div>`""")
    _, scope = frame_scopes(await app.snapshot())
    target = Step(op, "role:table:Comparison", "visible" if op == "check" else msgspec.UNSET, scope)
    result = await app.act([target], screenshot=True)
    assert result.ok and result.screenshot_path
    pixels = await _pixel_counts(page, result.screenshot_path)
    assert pixels["lime"] == 640 * 180 - 120 * 24 and pixels["masked"] == 0

    await page.evaluate("""document.body.insertAdjacentHTML('beforeend',
        '<div style="position:fixed;inset:0 0 50% 0;background:red"></div>')""")
    blocked = await app.act([target], screenshot=True)
    assert not blocked.ok and blocked.screenshot_path and "obscured" in str(blocked.error)
    assert blocked.check_failed is msgspec.UNSET


async def _pixel_counts(page: Page, screenshot: str) -> dict[str, int]:
    pixels: dict[str, int] = await page.evaluate(
        """async png => {
        const img = new Image();
        img.src = 'data:image/png;base64,' + png;
        await img.decode();
        const canvas = document.createElement('canvas');
        canvas.width = img.width; canvas.height = img.height;
        const ctx = canvas.getContext('2d');
        ctx.drawImage(img, 0, 0);
        const {data} = ctx.getImageData(0,0,img.width,img.height);
        let lime = 0, masked = 0, red = 0;
        for(let i = 0; i < data.length; i += 4) {
            if(data[i] === 0 && data[i+1] === 255 && data[i+2] === 0) lime++;
            if(data[i] === 255 && data[i+1] === 0 && data[i+2] === 255) masked++;
            if(data[i] === 255 && data[i+1] === 0 && data[i+2] === 0) red++;
        }
        return {lime, masked, red};
    }""",
        base64.b64encode(Path(screenshot).read_bytes()).decode(),
    )
    return pixels


@pytest.mark.parametrize("op", ["check", "wait"])
@pytest.mark.parametrize(
    ("cover", "events", "inside"),
    [
        ("none", "auto", False),
        ("auto", "auto", False),
        (None, "none", False),
        (None, "auto", False),
        ("none", "auto", True),
        ("auto", "auto", True),
        (None, "none", True),
    ],
)
async def test_checkpoint_uses_visibility_independent_of_pointer_events(
    app: Harness,
    op: Literal["check", "wait"],
    cover: str | None,
    events: str,
    inside: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_viewport_size({"width": 1280, "height": 720})
    table = f"""<div role="table" aria-label="Comparison"
        style="width:400px;height:100px;background:lime;pointer-events:{events}">"""
    panel = (
        f'<div style="position:fixed;inset:0;background:red;pointer-events:{cover}"></div>' if cover else ""
    )
    if inside:
        table += '<div role="row" style="height:100%;background:lime"></div>' + panel
    await page.set_content(table + "</div>" + ("" if inside else panel))
    await app.snapshot()
    assert record(start("run", "/items/:id")) == 0
    expected = "Comparison visible"
    token = issue(capsys, expected=expected)
    step = Step(op, "role:table:Comparison", "visible" if op == "check" else msgspec.UNSET)
    result = await app.act([step], run_id=token, screenshot=True)
    assert result.screenshot_path and result.check_failed is msgspec.UNSET
    pixels = await _pixel_counts(page, result.screenshot_path)
    assert pixels["lime"] == (0 if cover else 400 * 100)
    assert pixels["red"] == (1280 * 720 if cover else 0)
    claim = dict(kind="assessment", case="C0", attempt=1, batch=token, actual=expected)
    assert record(claim | dict(decisive=True, conclusion="match")) == 0
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    if cover:
        assert "## C0 BLOCKED" in report and '"error":"cropped"' in report
        assert not result.ok and "obscured" in str(result.error)
    else:
        assert result.ok and "## C0 PASS" in report


@pytest.mark.parametrize(
    ("clip", "reveal", "follow_up"),
    [
        ("#amount {overflow:hidden;text-overflow:ellipsis}", "width:360px", False),
        ("#amount {overflow:hidden}", "overflow:hidden;white-space:normal", False),
        ("#amount {overflow:hidden}", "overflow:hidden;white-space:normal", True),
        ("main {width:90px;overflow:clip}", "width:360px", False),
        ("#amount {position:fixed;right:0}", "width:360px", False),
        ("#amount {width:360px;overflow:hidden} span {position:relative;top:-500px}", "width:360px", False),
        ("#amount {width:360px} span {clip-path:inset(100%)}", "width:360px", False),
    ],
)
async def test_checkpoint_needs_the_visible_total(
    app: Harness, clip: str, reveal: str, follow_up: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert (await app.act([HOME])).ok
    style = "font:20px monospace;width:90px;white-space:nowrap;"
    cropped, shown = set[bytes](), set[bytes]()
    for amount in ("125", "575"):
        run, total = "receipt-" + amount, "Total due: " + amount
        content = f"Total due: <span>{amount}</span>" if "span" in clip else total
        await app.page.set_content(
            f'<style>#amount {{{style}}} {clip}</style><main><div id="amount">{content}</div></main>'
        )
        assert record(start("run", "/items/:id"), run) == 0
        steps = [Step("check", "css:#amount", "text=" + total)]
        if follow_up:
            steps.append(Step("check", "css:#amount", "visible"))
        token = issue(capsys, run=run, expected=total)
        result = await app.act(steps, run_id=token, screenshot=True)
        assert result.screenshot_path and total not in str(result)
        cropped.add(Path(result.screenshot_path).read_bytes())
        assert not result.ok and result.check_failed is msgspec.UNSET
        claim = dict(kind="assessment", case="C0", actual=total, decisive=True, conclusion="match")
        assert record(claim | dict(attempt=1, batch=token), run) == 0
        assert main(argv=["report", run]) == 0
        report = capsys.readouterr().out
        assert "## C0 BLOCKED" in report and '"error":"cropped"' in report

        await app.page.locator("style").evaluate(
            "(el,css)=>el.textContent = css", f"#amount {{{style}{reveal}}}"
        )
        token = issue(capsys, attempt=2, run=run, expected=total)
        recovered = await app.act(steps, run_id=token, screenshot=True)
        assert recovered.ok and recovered.screenshot_path and total not in str(recovered)
        shown.add(Path(recovered.screenshot_path).read_bytes())
        assert record(claim | dict(attempt=2, batch=token), run) == 0
        assert main(argv=["report", run]) == 0
        assert "## C0 PASS" in capsys.readouterr().out
    assert len(cropped) == 1 and len(shown) == 2


@pytest.mark.parametrize("screenshot", [False, True])
async def test_clipped_total_stops_save(app: Harness, screenshot: bool) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <div style="width:90px;overflow:hidden">
            <div id="amount" style="font:20px monospace;white-space:nowrap;width:90px">Total due: 125</div>
        </div>
        <button onclick="window.saved=true">Save</button>
    """)
    steps = [Step("check", "css:#amount", "text=Total due: 125"), Step("click", "role:button:Save")]
    result = await app.act(steps, screenshot=screenshot)
    assert not result.ok and result.check_failed is msgspec.UNSET and "cropped" in str(result.error)
    assert not await app.page.evaluate("window.saved")


@pytest.mark.parametrize("expected", ["125", "575"])
async def test_checkpoint_distinguishes_a_clipped_child_from_a_wrong_total(
    app: Harness, expected: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <main><div style="font:20px monospace;width:90px;height:30px;overflow:hidden">
            Total due: 125
        </div></main>
    """)
    steps = [Step("check", "css:main", "text=Total due: " + expected)]
    clipped = await app.act(steps, screenshot=True)
    assert not clipped.ok and clipped.check_failed is msgspec.UNSET and "cropped" in str(clipped.error)
    await app.page.locator("div").evaluate("el => el.style.height = 'auto'")
    shown = await app.act(steps, screenshot=True)
    assert shown.ok == (expected == "125") and "Total due" not in str(shown)
    assert (shown.check_failed is True) == (expected == "575")


async def test_checkpoint_keeps_visible_text_beside_a_cropped_icon(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <main>Total due: 125<span style="display:inline-block;overflow:hidden;width:10px">
            <i style="display:block;background:lime;width:20px;height:10px"></i>
        </span></main>
    """)
    result = await app.act([Step("check", "css:main", "text=Total due: 125")], screenshot=True)
    assert result.ok and result.screenshot_path


def _shadow_button(depth: int) -> str:
    button = '<button id="accept">Accept</button>'
    for _ in range(depth):
        button = f"<div><template shadowrootmode=open>{button}</template></div>"
    return button


@pytest.mark.parametrize(
    ("depth", "target", "cover_inside"),
    [(1, None, True), (2, "role:button:Accept", False), (2, "css:#accept", True)],
)
async def test_checkpoint_in_open_shadow_roots(
    app: Harness, depth: int, target: str | None, cover_inside: bool
) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content('<body style="padding-top:75vh;height:200vh">' + _shadow_button(depth))
    tree = await app.snapshot()
    steps = [Step("check", target or ref(tree, "button Accept"), "visible")]
    assert (await app.act(steps)).ok
    clear = await app.act(steps, screenshot=True)
    assert clear.ok and clear.screenshot_path, clear.error
    assert await page.evaluate("scrollY") == 0

    await page.locator("#accept").evaluate(
        """(button, inside) => {
            const root = inside ? button.getRootNode() : document.body;
            root.appendChild(document.createElement('div')).style.cssText =
                'position:fixed;inset:0;background:red';
        }""",
        cover_inside,
    )
    blocked = await app.act(steps, screenshot=True)
    assert not blocked.ok and blocked.screenshot_path and "obscured" in str(blocked.error)
    assert blocked.check_failed is msgspec.UNSET


async def test_shadow_button_needs_an_unclipped_frame(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content('<main style="overflow:clip"><iframe></iframe></main>')
    await app.page.frames[1].set_content(_shadow_button(1))
    scope = frame_scopes(await app.snapshot())[0]
    steps = [Step("check", "role:button:Accept", "visible", scope)]
    assert (await app.act(steps, screenshot=True)).ok
    await app.page.locator("main").evaluate("el => el.style.width = '20px'")
    clipped = await app.act(steps, screenshot=True)
    assert not clipped.ok and clipped.screenshot_path and "cropped" in str(clipped.error)
    assert clipped.check_failed is msgspec.UNSET


async def test_shadow_button_checkpoint_rejects_a_reassigned_id(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(_shadow_button(2))

    async def move_id(monitor: Monitor) -> None:
        await monitor.settle()
        await app.page.locator("#accept").evaluate("""button => {
            const copy = button.cloneNode(true);
            button.removeAttribute('id');
            button.after(copy);
        }""")

    app.settle_hook = move_id
    steps = [Step("wait", "css:#accept"), Step("check", "css:#accept", "visible")]
    changed = await app.act(steps, screenshot=True)
    assert changed.steps_completed == 2 and changed.screenshot_path
    assert not changed.ok and "obscured" in str(changed.error) and changed.check_failed is msgspec.UNSET


@pytest.mark.parametrize("cover", ["outside", "inside", "pseudo", "open", "closed", "clipped", "edge"])
async def test_checkpoint_in_a_fractionally_positioned_frame(app: Harness, cover: str) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content('<iframe style="position:absolute;top:137.4375px"></iframe>')
    frame = page.frames[1]
    await frame.set_content('<button style="pointer-events:none">Submit</button><iframe></iframe>')
    scope = frame_scopes(await app.snapshot())[0]
    steps = [Step("wait", "role:button:Submit", scope=scope)]
    clear = await app.act(steps, screenshot=True)
    assert clear.ok and clear.screenshot_path
    style = "position:fixed;inset:0;background:red;pointer-events:none"
    if cover == "edge":
        cover, style = "closed", style + ";width:15px"
    if cover == "clipped":
        await frame.locator("button").evaluate("el => el.style.clipPath = 'inset(100%)'")
    elif cover == "pseudo":
        await frame.evaluate(
            """style => {
            document.head.appendChild(document.createElement('style')).textContent =
                'body::after {content:"";' + style + '}';
        }""",
            style,
        )
    else:
        host = page if cover == "outside" else frame
        await host.evaluate(
            """([cover,style]) => {
            const root = ['open','closed'].includes(cover)
                ? document.body.appendChild(document.createElement('div')).attachShadow({mode:cover})
                : document.body;
            root.appendChild(document.createElement('div')).style.cssText = style;
        }""",
            [cover, style],
        )
    blocked = await app.act(steps, screenshot=True)
    assert not blocked.ok and blocked.screenshot_path and "obscured" in str(blocked.error)
    assert blocked.check_failed is msgspec.UNSET


async def test_checkpoint_cannot_skip_deep_ancestors(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.evaluate("""() => {
        let body = document.body
        for (let depth=0; depth<10; depth++) {
            body.innerHTML = '<iframe></iframe>'
            body.style.margin = '0'
            body = body.firstChild.contentDocument.body
        }
        body.innerHTML = '<button>Deep</button>'
    }""")
    page = nav.ensure_page(app.conn, "/items/:id")
    chain = " >> ".join(["iframe"] * 10)
    nav.upsert_locator(app.conn, SavedLocator(page, "deep", chain, aria_role="button", aria_name="Deep"))
    result = await app.act([Step("check", "deep", "visible")], screenshot=True)
    assert not result.ok and result.screenshot_path and "obscured" in str(result.error)


@pytest.mark.parametrize(
    "scenario", ["mixed", "complete", "partial", "other-record", "other-revision", "other-build"]
)
async def test_oversized_comparison_needs_two_read_only_checkpoints(
    app: Harness, scenario: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.core.build import running_build
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    mixed = scenario == "mixed"
    run = "crop-" + scenario
    expected = "First and last rows visible"
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <button onclick="runs++;comparison.hidden=false">Compare</button>
        <main hidden id="comparison" style="height:1600px">
            <table><tr><td>First row</td></tr><tr><td style="padding-top:1500px">
                <span>Last row</span></td></tr></table>
        </main>
        <script>let runs = 0</script>
    """)
    trigger = Step("click", "text:Compare")
    if not mixed:
        assert (await app.act([trigger])).ok
    assert record(start(page="/items/:id"), run) == 0
    token = issue(capsys, run=run, expected=expected)
    steps = [Step("check", "css:main", "visible")]
    whole = await app.act([trigger, *steps] if mixed else steps, run_id=token, screenshot=True)
    assert not whole.ok and whole.screenshot_path and "cropped" in str(whole.error)
    batch = dict(kind="batch", case="C0", revision="abc", record="item1")
    assert record(batch | dict(attempt=1), run) == 1
    if mixed:
        assert "Record locked" in capsys.readouterr().err and await app.page.evaluate("runs") == 1
        return
    token = issue(capsys, attempt=2, run=run, expected=expected)
    views: set[bytes] = set()
    labels = ("First row",) if scenario == "partial" else ("First row", "Last row")
    for label in labels:
        if views:
            if scenario == "other-record":
                batch["record"] = "item2"
                assert record(batch | dict(attempt=2), run) == 1
                assert "Record alias" in capsys.readouterr().err
                old = Path(".dokimos/runs", run, "report.jsonl")
                old.write_text(old.read_text().replace(',"scoped":true', ""))
            if scenario == "other-revision":
                batch["revision"] = "def"
            if scenario == "other-build":
                prior = Path(".dokimos/runs", run, "report.jsonl")
                prior.write_text(prior.read_text().replace(running_build(), "0" * 64))
            assert record(batch | dict(attempt=2), run) == 0
            token = capsys.readouterr().out.strip()
        result = await app.act([Step("check", f"text:{label}", "visible")], run_id=token, screenshot=True)
        assert result.ok and result.screenshot_path
        views.add(Path(result.screenshot_path).read_bytes())
    assert len(views) == len(labels) and await app.page.evaluate("runs") == 1
    claim = dict(
        kind="assessment",
        case="C0",
        attempt=2,
        batch=token,
        actual=", ".join(labels),
        decisive=scenario != "partial",
        conclusion="match",
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert '"error":"cropped"' in report and "Uncertain action" not in report
    assert ("## C0 PASS" if scenario == "complete" else "## C0 BLOCKED") in report
    if scenario == "other-record":
        legacy = Path(".dokimos/runs", run, "report.jsonl")
        legacy.write_text(legacy.read_text().replace(',"require_same_record":true', ""))
        assert main(argv=["report", run]) == 0
        assert "## C0 PASS" in capsys.readouterr().out


async def test_original_screenshots_and_private_snapshot_values(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content("""
        <style>body {margin:0} input,div,iframe,select{display:block;width:180px;height:36px}</style>
        <input type="date" value="2026-01-01">
        <input type="search" value="North">
        <input type="password" value="masked-sentinel">
        <div role="combobox" autocomplete="on" aria-expanded="false"></div>
        <div contenteditable></div>
        <iframe srcdoc="<input value='nested-sentinel'>"></iframe>
        <select aria-label="Region"><option>North</option><option selected>West</option></select>
    """)
    await page.frame_locator("iframe").locator("input").wait_for()
    tree = await app.snapshot()
    assert "masked-sentinel" not in tree and "nested-sentinel" not in tree
    assert "West" in tree and "[selected=True]" in tree
    result = await app.act([Step("wait", "css:select")], screenshot=True)
    assert result.ok and result.screenshot_path and "sentinel" not in str(result)
    original = await page.screenshot()
    assert Path(result.screenshot_path).read_bytes() == original
    failure = await app.act([Step("wait", "css:input")])
    assert not failure.ok and failure.screenshot_path and "sentinel" not in str(failure)
    assert Path(failure.screenshot_path).read_bytes() == original


async def test_panel_outside_frame(app: Harness) -> None:
    assert (await app.act([Step("goto", "/panel")])).ok
    assert "Side result" not in await app.snapshot(max_lines=200)
    result = await app.act([Step("click", "text:Search"), Step("wait", "text:Side result")])
    assert result.ok
    page = await app.snapshot()
    (scope,) = frame_scopes(page)
    child = await app.snapshot(scope=scope)
    assert "Details" in child and "Side result" not in child
    whole = await app.snapshot(max_lines=200)
    assert "Side result" in whole and "Painted only" not in whole
    assert await app.page.evaluate(
        "document.querySelector('canvas').getContext('2d').getImageData(0,0,120,40).data.some(x=>x)"
    )
    assert await app.page.evaluate("[searches, writes]") == [1, 0]

    from dokimos.core.models import Locator as Saved

    page_id = nav.ensure_page(app.conn, "/panel")
    for i in range(25):
        nav.upsert_locator(app.conn, Saved(page_id, f"alias_{i:02}_" + "x" * 32, test_id=str(i)))
    clipped = (await app.snapshot()).splitlines()[3]
    assert "No match" in await app.snapshot(find="alias_00")
    assert clipped.startswith("Cached (effects unknown): alias_00_") and "alias_24" not in clipped


async def test_grid_continuation(app: Harness) -> None:
    from dokimos.core.models import Locator as Saved

    await app.act([Step("goto", "/long")])
    page = nav.ensure_page(app.conn, "/long")
    for cached in (False, True):
        if cached:
            for i in range(25):
                nav.upsert_locator(app.conn, Saved(page, f"saved_{i}", test_id=f"item{i}"))
        for limit in (0, 201, 400):
            with pytest.raises(ValueError, match="1 to 200"):
                await app.snapshot(max_lines=limit)
        for limit in (1, 2, 55, 200):
            tree = await app.snapshot(max_lines=limit)
            rows = tree.splitlines()[2:-1]
            assert len(rows) <= limit and "main Choices" in rows[0] and "next=" in rows[-1]
            assert "pass scope=" not in tree
            if cached and limit >= 55:
                assert rows[1].startswith("Cached (effects unknown): saved_0, ") and "saved_24" in rows[1]
            else:
                assert "Cached" not in tree
    first = await app.snapshot(max_lines=1)
    cursor = first.split("next=")[1].split()[0]
    assert len(first.splitlines()) == 4
    with pytest.raises(ValueError, match="Invalid cursor combination"):
        await app.snapshot("bad", cursor=cursor)
    with pytest.raises(ValueError, match=rf"Invalid cursor \(never issued\)\. Newest cursor={cursor}\."):
        await app.snapshot(cursor=cursor + "0")
    items: list[int] = []
    cache_rows = 0
    part = first
    while True:
        body = "\n".join(part.splitlines()[2:-1])
        assert len(body) <= 6000 and len(body.splitlines()) <= 200 and "hidden" not in body
        items.extend(map(int, re.findall(r"Choice (\d+)", body)))
        cache_rows += body.count("Cached (effects unknown):")
        if "next=" not in body:
            break
        part = await app.snapshot(max_lines=200, cursor=body.split("next=")[-1].split()[0])
    assert items == list(range(270)) and cache_rows == 1
    assert ref(part, "button Finish") != ref(part, "button More options")
    assert (await app.act([Step("click", ref(part, "button Finish"))])).ok
    assert await app.page.title() == "Done"
    assert await app.page.evaluate("[primary,menus]") == [1, 0]
    current = await app.snapshot()
    cursor = current.split("next=")[1].split()[0]
    await app.act([Step("wait", ref(current, "button Choice 0")), Step("hover", "text:Choice 0")])
    with pytest.raises(ValueError, match="cancelled by action"):
        await app.snapshot(cursor=cursor)
    cursor = (await app.snapshot()).split("next=")[1].split()[0]
    await app.snapshot()
    with pytest.raises(ValueError, match="tree replaced"):
        await app.snapshot(cursor=cursor)
    cursor = (await app.snapshot()).split("next=")[1].split()[0]
    await app.page.reload()
    with pytest.raises(ValueError, match="frame navigated"):
        await app.snapshot(cursor=cursor)


def next_cursor(page: str) -> str:
    return page.split("next=")[1].split()[0]


async def test_issued_cursors_can_be_read_again(app: Harness) -> None:
    assert (await app.act([Step("goto", "/long")])).ok
    first = await app.snapshot()
    start = next_cursor(first)
    second = await app.snapshot(cursor=start)
    assert await app.snapshot(cursor=start) == second
    choice = ref(second, "button Choice")
    read = [Step("wait", "text:Choice 3"), Step("check", choice, "visible")]
    assert (await app.act(read, screenshot=True)).ok
    assert await app.snapshot(cursor=start) == second
    short = await app.snapshot(cursor=start, max_lines=2)
    final = next_cursor(short)
    resumed = await app.snapshot(cursor=final, max_lines=200)
    assert second.splitlines()[3] == resumed.splitlines()[2]
    rest = next_cursor(second)
    guess = rest.split(":")[0] + ":9999"
    with pytest.raises(ValueError, match=f"never issued.*Newest cursor={next_cursor(resumed)}"):
        await app.snapshot(cursor=guess)
    last = resumed
    while "next=" in last:
        assert "Scan complete" not in last
        final = next_cursor(last)
        last = await app.snapshot(cursor=final, max_lines=200)
    assert "Scan complete" in last
    assert "Scan complete" not in await app.snapshot(cursor=start)
    assert await app.snapshot(cursor=final, max_lines=200) == last
    assert (await app.act([Step("click", choice)])).ok
    for cancelled in (start, rest):
        with pytest.raises(ValueError, match="cancelled by action"):
            await app.snapshot(cursor=cancelled)


@pytest.mark.parametrize(
    "step",
    [
        Step("fill", "role:textbox:Note", "draft"),
        Step("select", "role:combobox:Size", "Large"),
        Step("press", "role:textbox:Note", "a"),
        Step("hover", "role:textbox:Note"),
        Step("eval", value="1"),
        Step("scroll", scope="LIST"),
        Step("back"),
        Step("reload"),
    ],
    ids=lambda step: step.op,
)
async def test_other_steps_cancel_cursors(app: Harness, step: Step) -> None:
    for _ in range(2):
        assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<input aria-label=Note><select aria-label=Size><option>Small<option>Large</select>"
        "<ul aria-label=List style='height:60px;overflow-y:auto'>" + "<li>Row</li>" * 90 + "</ul>"
    )
    first = await app.snapshot()
    if step.scope == "LIST":
        step = msgspec.structs.replace(step, scope=ref(first, "list List"))
    await app.act([step])
    with pytest.raises(
        ValueError, match=r"Invalid cursor \((cancelled by action|scrolled|frame navigated)\)"
    ):
        await app.snapshot(cursor=next_cursor(first))


async def test_filtered_view_registry(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content("""
      <main><dialog open aria-label="Edit">
      <input aria-label="Quantity" value="private-value">
      <button onclick="hits++">Unrelated</button><button hidden>Invisible</button>
      <button>token=masked-sentinel</button>
      <iframe srcdoc="<button>Details</button>"></iframe>
      <iframe srcdoc="<button>Details</button>"></iframe>
      </dialog></main><script>let hits=0</script>""")
    await page.frame_locator("iframe").last.get_by_text("Details").wait_for()
    whole = await app.snapshot()
    old = ref(whole, "button Unrelated")
    dialog = ref(whole, "dialog Edit")
    known_iframes = re.findall(r"(s\d+:(?:f\d+)?e\d+) (s\d+:f\d+) iframe", long_refs(whole))
    assert len(known_iframes) == 2
    subtree = await app.snapshot(scope=dialog, find="quantity")
    assert "textbox Quantity" in subtree and "Unrelated" not in subtree
    assert "Filtered" not in whole and "Filtered" in subtree
    assert "unfiltered browser_snapshot" in await app.snapshot(find="Details")
    expected = (await app.snapshot(find="not-here")).partition("\n")[2]
    assert "No match in this accessible view" in expected
    for query in ("private-value", "masked-sentinel", "Invisible", ".*", "token=", old, "X" * 80):
        assert (await app.snapshot(find=query)).partition("\n")[2] == expected
        assert "next=" not in expected
        assert "Stale" in str((await app.act([Step("wait", old)])).error)
    tree = await app.snapshot(find="dEtAiLs", max_lines=1)
    assert "next=" in tree and "Unrelated" not in tree and "Details" not in tree
    cursor = tree.split("next=")[1].split()[0]
    find, combined = "nonblank characters for find", "Invalid cursor combination"
    for bad, message in (
        ({"find": " "}, find),
        ({"find": "x" * 81}, find),
        ({"cursor": cursor, "find": "valid"}, combined),
        ({"scope": old, "find": "x"}, "Stale reference"),
    ):
        with pytest.raises(ValueError, match=message):
            await app.snapshot(scope=bad.get("scope"), cursor=bad.get("cursor"), find=bad.get("find"))
    generation = cursor.partition(":")[0]
    excluded = generation + ":" + old.partition(":")[2]
    later_ref = generation + ":" + known_iframes[0][0].partition(":")[2]
    later_frame = generation + ":" + known_iframes[0][1].partition(":")[2]
    for unavailable in (excluded, later_ref, later_frame):
        with pytest.raises(ValueError, match="Unlisted"):
            await app.snapshot(scope=unavailable)
    first_ref = re.search(r"(s\d+:e\d+)", long_refs(tree))
    assert first_ref
    tail = await app.snapshot(cursor=cursor)
    assert tail.count("button Details") == 2
    tail_iframes = re.findall(r"(s\d+:(?:f\d+)?e\d+) (s\d+:f\d+) iframe", long_refs(tail))
    assert len(tail_iframes) == 2
    assert (await app.act([Step("wait", first_ref[1])])).ok
    assert not (await app.act([Step("click", excluded)])).ok
    assert await page.evaluate("hits") == 0
    assert (await app.act([Step("wait", "text:Details", scope=tail_iframes[1][1])])).ok
    assert (await app.snapshot(find="xyz")).partition("\n")[2] == expected
    assert "tree replaced" in str((await app.act([Step("wait", tail_iframes[0][0])])).error)


async def test_a_ref_past_the_listed_lines_names_the_cursor(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    buttons = "".join(f"<button onclick='hits++'>B{i}</button>" for i in range(90))
    await app.page.set_content(f"<script>let hits = 0</script>{buttons}")
    old = ref(await app.snapshot(max_lines=200), "button B80")
    tree = await app.snapshot()
    target, current = old.rpartition(":")[2], snapshot_id_of(tree)
    cut = await app.act([Step("click", target)], snapshot_id=current)
    assert not cut.ok and cut.steps_completed == 0
    assert "Unlisted" in str(cut.error) and f"Read cursor={next_cursor(tree)}" in str(cut.error)
    unknown = await app.act([Step("click", "e99999")], snapshot_id=current)
    assert "Unlisted" in str(unknown.error) and "listed lines" not in str(unknown.error)
    assert await app.page.evaluate("hits") == 0
    await app.snapshot(cursor=next_cursor(tree), max_lines=200)
    assert (await app.act([Step("click", target)], snapshot_id=current)).ok
    assert await app.page.evaluate("hits") == 1


async def test_frame_diagnostics(app: Harness) -> None:
    page = app.page
    assert (await app.act([HOME])).ok
    for path in ("/fresh-a", "/fresh-b"):
        assert (await app.act([Step("goto", path)])).ok
        tree = await app.snapshot()
        (owner, outer), (_, inner) = re.findall(r"(s\d+:(?:f\d+)?e\d+) (s\d+:f\d+) iframe", long_refs(tree))
        inferred = owner.partition("e")[0]
        page.set_default_timeout(120)
        for scope, message in (
            (inferred, "Unlisted"),
            (owner, "Iframe owner"),
            (None, "main page"),
            (outer, "frame"),
            ("", "Omit scope"),
        ):
            result = await app.act([Step("click", "text:Details", scope=scope)])
            assert not result.ok and result.steps_completed == 0 and message in str(result.error)
            if scope in (None, outer):
                assert "filters" in str(result.error) and "Stale" not in str(result.error)
        page.set_default_timeout(4000)
        assert (await app.act([Step("wait", "role:button:Details", scope=inner)])).ok
        button = ref(tree, "button Details")
        for target in ("role:searchbox", "role:button[name=Details]", "role:button:"):
            result = await app.act([Step("click", target, scope=inner)])
            assert "role:button:Details" in str(result.error) and result.steps_completed == 0
        assert "already includes" in str((await app.act([Step("wait", button, scope=inner)])).error)
        assert "steps[i].scope" in str((await app.act([Step("click", inner)])).error)
        assert (await app.act([Step("click", button), Step("wait", button)])).ok
    await page.set_content("<button>Item: One</button><button>Same</button><button>Same</button>")
    assert (await app.act([Step("wait", "role:button:Item: One")])).ok
    assert (await app.act([Step("check", "role:button:Item: One", "visible")])).ok
    assert not (await app.act([Step("click", "role:button:Same")])).ok


async def test_timeout_diagnostics(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await app.act([HOME])).ok
    for method, step in (("goto", HOME), ("evaluate", Step("eval", value="0"))):
        monkeypatch.setattr(app.page, method, AsyncMock(side_effect=TimeoutError("private")))
        timed = await app.act([step])
        assert timed.error == f"{step.op} timed out. Check readiness."
    broad = await app.snapshot(find="Details")
    assert "Unfiltered" in broad and "button Submit" in broad
    tree = await app.snapshot(find="Details")
    assert len(frame_scopes(tree)) == 2
    assert "button Details" in tree and "button Submit" not in tree


async def test_generation_limit_and_filter_clipping(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        f"<button>{'a' * 160}clipped</button>unstructured text"
        "<input value='hidden'>"
        "<div role='searchbox' contenteditable>hidden<p>more</p></div>"
    )
    page = nav.ensure_page(app.conn, "/items/:id")
    nav.upsert_locator(app.conn, SavedLocator(page, "hidden", test_id="hidden"))
    live = LivePage(app.cfg, app.conn, app.page, count(9_999_999_999_997))

    async def capture(request: Snapshot) -> str:
        return (await live.execute(request)).text

    try:
        for query in ("hidden", "clipped"):
            assert "No match" in await capture(Snapshot(max_lines=1, find=query))
        final = await capture(Snapshot(max_lines=1))
        assert final.startswith("snapshot=s9999999999999\n") and "next=s9999999999999:1" in final
        assert "\ne1 " in final
        cursor = final.split("next=")[1].split()[0]
        rest = await capture(Snapshot(cursor=cursor, max_lines=200))
        assert all(kind in rest for kind in ("textbox", "searchbox", "unstructured text"))
        assert "hidden" not in rest.replace("Cached (effects unknown): hidden", "")
        for request in (Snapshot(max_lines=1), Snapshot(cursor=cursor)):
            with pytest.raises(ValueError, match="exhausted"):
                await capture(request)
        spent = await live.execute(Act([Step("click", "s9999999999999:e1")]))
        assert spent.result and spent.result.error and "exhausted" in spent.result.error
    finally:
        await live.close()


async def test_act_inline_snapshot_and_live_refs(app: Harness) -> None:
    import msgspec

    plain = await app.act([HOME])
    assert plain.ok and plain.snapshot is msgspec.UNSET

    inline = await app.act([Step("goto", "/items/1")], snapshot=True)
    assert inline.ok and isinstance(inline.snapshot, str)
    assert "textbox Note" in inline.snapshot and "button Open" in inline.snapshot
    sid = snapshot_id_of(inline.snapshot)
    note_ref = next(line.split()[0] for line in inline.snapshot.splitlines() if "textbox Note" in line)
    steps = [Step("fill", note_ref, "typed"), Step("eval", value="note.value")]
    used = await app.act(steps, snapshot_id=sid)
    assert used.ok and "typed" in used.eval_results[0]

    failed = await app.act([Step("wait", "text:NeverAppears")], snapshot=True)
    assert not failed.ok and isinstance(failed.snapshot, str)
    assert "timed out" in str(failed.error) and "textbox Note" in failed.snapshot


@pytest.mark.parametrize("count", [100, 140])
async def test_default_snapshot_shows_more_controls_and_preserves_its_cursor(
    app: Harness, count: int
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("".join(f"<button>B{i:03d}</button>" for i in range(count)))
    requests = (Act([Step("check", "role:button:B000", "visible")], snapshot=True), Snapshot())
    for request in requests:
        outcome = await app.browser.execute(request)
        assert not outcome.error
        tree = outcome.result.snapshot if outcome.result else outcome.text
        assert isinstance(tree, str) and "button B099" in tree and len(tree.encode()) <= 5900
        if count == 100:
            assert "next=" not in tree
        else:
            tail = await app.snapshot(cursor=next_cursor(tree), max_lines=200)
            assert snapshot_id_of(tail) == snapshot_id_of(tree) and "next=" not in tail
            assert (await app.act([Step("wait", ref(tail, "button B139"))])).ok


async def test_snapshot_byte_budget_keeps_wide_text_pageable(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    for width in range(120, 132):
        wide = "界" * width
        await app.page.set_content("".join(f"<button>R{i:03d} {wide}</button>" for i in range(30)))
        page = (await app.browser.execute(Snapshot())).text
        assert "next=" in page
        seen = []
        for _ in range(3):
            body = page.split("<untrusted_evidence>\n", 1)[1].split("\n</untrusted_evidence>", 1)[0]
            assert len(body.encode()) <= 5900
            seen.extend(re.findall(r"button R(\d+)", body))
            if "next=" not in body:
                break
            page = await app.snapshot(cursor=next_cursor(page), max_lines=200)
        assert seen == [f"{i:03d}" for i in range(30)]


async def test_removed_panel_interrupts_requested_snapshot(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<section aria-label='Panel'><button onclick='this.parentElement.remove()'>Close</button></section>"
    )
    tree = await app.snapshot()
    scope = next(line.split()[0] for line in tree.splitlines() if "region Panel" in line)
    result = (
        await app.browser.execute(
            Act(
                [Step("click", "role:button:Close")],
                snapshot=True,
                scope=scope,
                snapshot_id=snapshot_id_of(tree),
            )
        )
    ).result
    assert result and not result.ok and result.steps_completed == 1
    assert result.snapshot is msgspec.UNSET and result.check_failed is msgspec.UNSET
    assert result.error and "fresh snapshot" in result.error and "Never replay" in result.error
    assert not await app.page.get_by_role("region", name="Panel").count()


async def test_short_refs_travel_with_snapshot_id(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<main><button onclick='hits++'>Count</button><input aria-label='Note'></main>"
        "<script>let hits=0</script>"
    )
    tree = await app.snapshot()
    first, *rows = tree.splitlines()
    snapshot_id = first.removeprefix("snapshot=")
    assert re.fullmatch(r"s\d+", snapshot_id) and not re.search(r"s\d+:", "\n".join(rows))
    short = re.search(r"(e\d+) button Count", tree)
    assert short
    button = short[1]
    assert (await app.act([Step("click", button)], snapshot_id=snapshot_id)).ok
    assert await app.page.evaluate("hits") == 1
    full = f"{snapshot_id}:{button}"
    assert (await app.act([Step("click", full)])).ok
    assert await app.page.evaluate("hits") == 2
    missing = await app.act([Step("click", button)])
    assert not missing.ok and "snapshot_id" in str(missing.error)
    mixed = await app.act([Step("click", "s1:" + button)], snapshot_id=snapshot_id)
    assert not mixed.ok and "snapshot_id" in str(mixed.error)
    main = re.search(r"(?m)^ *(e\d+) main", tree)
    assert main
    scoped = await app.snapshot(scope=main[1], snapshot_id=snapshot_id)
    assert scoped.splitlines()[0] != first and "button Count" in scoped
    with pytest.raises(ValueError, match="Stale reference"):
        await app.snapshot(scope=button, snapshot_id=snapshot_id)
    # A stale snapshot_id stops the whole call, including steps that use no ref.
    stale = await app.act([Step("click", "text:Count"), Step("click", button)], snapshot_id=snapshot_id)
    assert not stale.ok and stale.steps_completed == 0 and "Stale reference (" in str(stale.error)
    assert await app.page.evaluate("hits") == 2
    # snapshot_id is checked only when it gave a short ref its ID, but its format is always checked.
    assert (await app.act([Step("click", "text:Count")], snapshot_id=snapshot_id)).ok
    assert await app.page.evaluate("hits") == 3
    malformed = await app.act([Step("click", "text:Count")], snapshot_id="x")
    assert not malformed.ok and "Copy snapshot_id" in str(malformed.error)
    with pytest.raises(ValueError, match="Copy snapshot_id"):
        await app.snapshot(snapshot_id="x")
    newer = snapshot_id_of(await app.snapshot())
    assert (await app.act([HOME])).ok
    for old in (snapshot_id, newer):
        gone = await app.act([Step("click", "e1")], snapshot_id=old)
        assert not gone.ok and "Stale reference (" in str(gone.error)
    inline = await app.act([HOME], snapshot=True)
    assert isinstance(inline.snapshot, str) and inline.snapshot.startswith("snapshot=s")
    pages = await app.snapshot(max_lines=2)
    cursor = pages.split("next=")[1].split()[0]
    # With a cursor, snapshot_id is ignored and the cursor rules apply.
    with pytest.raises(ValueError, match="Use cursor alone"):
        await app.snapshot(scope="e1", cursor=cursor)
    with pytest.raises(ValueError, match="Use cursor alone"):
        await app.snapshot(scope="e1", cursor=cursor, snapshot_id="x")
    assert (await app.snapshot(cursor=cursor, snapshot_id="x")).splitlines()[0] == pages.splitlines()[0]


class LookupPage(Page):
    """Record how a step looks for its control, and answer as the real page does."""

    def __init__(self, page: Page) -> None:
        super().__init__(page._impl_obj)
        self.role_searches = list[str]()
        self.found = list[Mock]()

    def get_by_role(self, role: Any, **options: Any) -> Locator:
        self.role_searches.append(role)
        return super().get_by_role(role, **options)

    def get_by_ref(self, ref: str) -> Locator:
        self.found.append(Mock(spec=Locator, wraps=super().get_by_ref(ref)))
        return self.found[-1]


async def test_main_frame_ref_shortcuts(app: Harness) -> None:
    """A Ref in the main page needs no search for its frame or for a numbered button."""
    assert (await app.act([Step("goto", "/counts")])).ok
    await app.page.set_content('<input aria-label="Search">')
    page = nav.ensure_page(app.conn, "/counts")
    watched = LookupPage(app.page)
    live = LivePage(app.cfg, app.conn, watched, count(1))
    try:
        search = ref((await live.execute(Snapshot())).text, "textbox Search")
        outcome = await live.execute(Act([Step("click", search)]))
    finally:
        await live.close()
    assert outcome.result and outcome.result.ok, outcome.result
    assert await app.page.evaluate("document.activeElement.ariaLabel") == "Search"
    assert watched.found and not any(found.element_handle.await_count for found in watched.found)
    assert watched.role_searches == []
    assert nav.get_locator(app.conn, page, "textbox_search") == SavedLocator(
        page, "textbox_search", aria_role="textbox", aria_name="Search"
    )


class ReloadedPage(Page):
    """A page that loads again just after a Snapshot reads it, before the Snapshot is delivered."""

    pending = False

    async def aria_snapshot_json(self, **options: Any) -> list[Any]:
        tree: list[Any] = await super().aria_snapshot_json(**options)
        if self.pending:
            self.pending = False
            await self.reload()
        return tree


async def test_a_document_replaced_during_its_snapshot_ends_the_refs(app: Harness) -> None:
    """The new page looks the same, so only the replaced document tells them apart."""
    assert (await app.act([Step("goto", "/counts")])).ok
    page = ReloadedPage(app.page._impl_obj)
    live = LivePage(app.cfg, app.conn, page, count(1))
    try:
        page.pending = True
        button = ref((await live.execute(Snapshot())).text, "button 1 New")
        outcome = await live.execute(Act([Step("click", button)]))
        assert outcome.result and "Stale reference (frame navigated)" in str(outcome.result.error)
    finally:
        await live.close()
    assert not page.pending


async def test_document_and_frame_lifetime(app: Harness) -> None:
    await app.act([HOME])
    tree = await app.snapshot()
    main = ref(tree, "button Open")
    nested = ref(tree, "button Submit")
    await app.page.evaluate("history.replaceState({}, '', '?filter=blue')")
    await app.page.frame_locator("#form").locator("body").evaluate("() => history.pushState({}, '', '?q=x')")
    assert (await app.act([Step("wait", main), Step("wait", nested)])).ok
    await app.page.locator("#form").evaluate("el => el.remove()")
    assert "Stale reference" in str((await app.act([Step("wait", main)])).error)
    await app.act([Step("goto", "/counts")])
    old = ref(await app.snapshot(), "button 1 New")
    await app.page.reload()
    assert "Stale reference" in str((await app.act([Step("click", old)])).error)
    assert await app.page.evaluate("count") == 1


@pytest.mark.parametrize("check", ["hidden", "count=0"])
async def test_checking_a_vanished_ref_requires_the_snapshot_that_listed_it(app: Harness, check: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <button>Row A</button><button id="row-b">Row B</button>
        <button onclick="document.querySelector('#row-b').remove()">Remove</button>
    """)
    previous = ref(await app.snapshot(), "button Row B")
    assert (await app.act([Step("click", "role:button:Remove")])).ok
    assert (await app.act([Step("check", previous, check)])).ok

    current = snapshot_id_of(await app.snapshot())
    for token, snapshot_id in ((previous, None), (previous, current), (previous.split(":")[1], current)):
        refused = await app.act([Step("check", token, check)], snapshot_id=snapshot_id)
        assert not refused.ok and refused.steps_completed == 0
        assert "stable selector" in str(refused.error) and "verified scope" in str(refused.error)
    assert (await app.act([Step("check", "testid:row-b", check)])).ok


async def test_batch_rejects_stale_and_recycled_refs_before_click(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
      <button onclick="hits++">First</button>
      <table><tr aria-label="Order"><td id="record">Alpha</td>
        <td><button onclick="hits++">Edit</button></td></tr></table>
      <script>let hits=0</script>""")
    old = ref(await app.snapshot(), "button Edit")
    partial = await app.snapshot(max_lines=1)
    unlisted = snapshot_id_of(partial) + ":" + old.split(":")[1]
    assert "Unlisted" in str((await app.act([Step("click", unlisted)])).error)
    tree = await app.snapshot()
    current = ref(tree, "button Edit")
    for bad in (Step("click", old), Step("wait", "text:First", scope=old)):
        result = await app.act([Step("click", "text:First"), bad])
        assert result.steps_completed == 0 and snapshot_id_of(tree) in str(result.error)
    assert (await app.act([Step("wait", current)])).ok
    scoped = await app.snapshot(scope=ref(tree, "cell\n"))
    current = ref(scoped, "button Edit")
    assert (await app.act([Step("wait", current)])).ok
    await app.page.evaluate("document.querySelector('#record').textContent='Beta'")
    for last in (Step("click", current), Step("check", current, "hidden"), Step("check", current, "count=0")):
        recycled = await app.act([Step("click", "text:First"), last])
        assert recycled.steps_completed == 0 and "Stale reference" in str(recycled.error)
    assert await app.page.evaluate("hits") == 0
    fresh = ref(await app.snapshot(), "button Edit")
    changed = await app.act(
        [Step("eval", value="document.querySelector('td button').textContent='New'; 0"), Step("click", fresh)]
    )
    assert changed.steps_completed == 1 and "Stale reference" in str(changed.error)
    assert await app.page.evaluate("hits") == 0


async def test_bounded_scroll_replaces_refs_and_finds_deferred_rows(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
      <section aria-label="Orders" style="overflow:auto;height:80px"
        onscroll="this.querySelector('button').textContent='Next item'">
        <button>First item</button><div style="height:1000px"></div><button>Mounted</button>
      </section>""")
    assert "Mounted" in await app.snapshot(find="Mounted")
    tree = await app.snapshot()
    old = ref(tree, "button First item")
    for i in range(5):
        move = Step("scroll", scope=ref(tree, "region Orders"))
        result = await app.act([move], screenshot=i == 0)
        assert result.ok and result.steps_completed == 1 and isinstance(result.snapshot, str)
        assert "Next item" in result.snapshot and snapshot_id_of(tree) != snapshot_id_of(result.snapshot)
        tree = result.snapshot
        if i == 0:
            assert result.screenshot_path and not (await app.act([Step("click", old)])).ok
    limit = await app.act([Step("scroll", scope=ref(tree, "region Orders"))])
    assert not limit.ok and "limit" in str(limit.error)
    auto = await app.act([Step("check", "text:Mounted", "visible")], screenshot=True)
    assert not auto.ok and "limit" in str(auto.error) and auto.check_failed is msgspec.UNSET
    assert await app.page.evaluate("document.querySelector('section').scrollTop") == 400


async def test_scroll_needs_one_verified_region(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.frame_locator("#form").frame_locator("iframe").get_by_text("Details").wait_for()
    frame = app.page.frames[-1]
    await frame.set_content('<div style="height:2000px">Top</div><button>Bottom</button>')
    tree = await app.snapshot()
    inner = frame_scopes(tree)[-1]
    move = Step("scroll", scope=inner)
    for steps in ([Step("scroll")], [HOME, move], [Step("scroll", scope=ref(tree, "button Open"))]):
        rejected = await app.act(steps)
        assert not rejected.ok and rejected.steps_completed == 0
    result = await app.act([move])
    assert result.ok and isinstance(result.snapshot, str) and "Bottom" in result.snapshot
    assert await frame.evaluate("scrollY > 0") and await app.page.evaluate("scrollY === 0")
    Path(".dokimos/runs").mkdir(exist_ok=True)
    Path(".dokimos/runs/unwritable").touch()
    failed = await app.act(
        [Step("scroll", scope=frame_scopes(result.snapshot)[-1])], run_id="unwritable", screenshot=True
    )
    assert not failed.ok and failed.steps_completed == 1 and not failed.screenshot_path
    assert isinstance(failed.snapshot, str) and snapshot_id_of(failed.snapshot) != snapshot_id_of(
        result.snapshot
    )


async def test_child_filter_keeps_its_query(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.route("**/graphql/filter", lambda route: route.fulfill(json={"data": {"items": []}}))
    update = """() => {
        const child = document.querySelector('iframe').contentWindow;
        child.history.pushState({}, '', '?filter=Open');
        return child.fetch('/graphql/filter').then(r => r.status);
    }"""
    result = await app.act([Step("eval", value=update)])
    assert result.ok and result.evidence and result.evidence["graphql_checked"] == 1
    assert "graphql_during_load" not in result.evidence


async def test_frame_starts_during_capture(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold(route: Route) -> None:
        entered.set()
        await release.wait()
        await route.fulfill(content_type="text/html", body="Ready")

    await app.page.route("**/slow-child", hold)
    monitor = Monitor(app.page, app.cfg.app, testing=True)

    async def capture() -> bytes:
        await app.page.evaluate(
            "document.body.appendChild(document.createElement('iframe')).src='/slow-child'"
        )
        await asyncio.wait_for(entered.wait(), 3)
        return await app.page.screenshot()

    try:
        _, (_, counts, _) = await monitor.run(capture)
        assert counts["frame_load_incomplete"] == 1
        assert "frame_load_incomplete" not in monitor.checkpoint().counts
    finally:
        release.set()
        monitor.close()


@pytest.mark.parametrize("target", ["css:[", "unknown-intent"])
async def test_ice_interrupted_read(app: Harness, capsys: pytest.CaptureFixture[str], target: str) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert record(start("run")) == 0
    assert (await app.act([HOME])).ok
    token = issue(capsys)
    attempt = await app.act([Step("wait", target)], run_id=token)
    assert not attempt.ok and attempt.steps_completed == 0
    if target == "unknown-intent":
        assert all(prefix in str(attempt.error) for prefix in ["css:", "testid:", "role:", "text:"])
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "Uncertain action" not in text and "## C0 BLOCKED" in text
    fresh = issue(capsys, attempt=2)
    assert (await app.act([Step("check", "text:Open", "visible")], run_id=fresh, screenshot=True)).ok


async def test_ice_panel(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <section><input aria-label="Frost"><span hidden id="hint" style="color:red">Select a thread</span>
    <footer style="position:fixed;bottom:0">
      <button onclick="hint.hidden=false">Bind</button><button>Cancel</button>
    </footer>
    </section>""")
    await app.snapshot()
    assert (await app.act([Step("click", "text:Bind")])).ok
    tree = await app.snapshot(find="missing")
    assert "Unfiltered" in tree and "Fixed region Bind" in tree and "Fixed region Cancel" in tree
    assert "Check validation: Select a thread" in tree


async def test_cut_emoji_keeps_the_server_running(app: Harness) -> None:
    from dokimos.surface.mcp_server import Server

    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<div role=alert>" + "x" * 139 + "📦</div><button id=b>Go</button><h1 id=h></h1>"
        "<script>b.ariaLabel='Bind \\ud83d'; h.textContent='Half \\ud83d'</script>"
    )
    server = Server(app.browser.database, browser=app.browser)
    for name, arguments in (
        ("browser_snapshot", {}),
        ("browser_act", {"steps": [{"op": "eval", "value": "h.textContent"}], "snapshot": True}),
        ("browser_act", {"steps": [{"op": "check", "target": "text:Missing", "value": "visible"}]}),
    ):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
        reply = await server.reply(
            msgspec.json.encode(request | {"params": {"name": name, "arguments": arguments}})
        )
        assert reply and msgspec.json.encode(reply)


async def test_info_only_keeps_the_page_refs_and_cursor(app: Harness) -> None:
    from dokimos.surface.mcp_server import Server

    assert (await app.act([HOME])).ok
    rows = "".join(f"<button onclick=\"document.title='{n}'\">Row {n}</button>" for n in range(9))
    await app.page.set_content(rows)
    tree = await app.snapshot(max_lines=4)
    before = await app.page.content()
    server = Server(app.browser.database, browser=app.browser)
    params = {"name": "browser_snapshot", "arguments": {"info_only": True}}
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    for _ in range(2):
        reply = await server.reply(msgspec.json.encode(request))
        assert reply and "\nnow=" in reply["result"]["content"][0]["text"]
    assert await app.page.content() == before
    assert "Row 8" in await app.snapshot(max_lines=55, cursor=tree.split("next=")[1].split()[0])
    assert (await app.act([Step("click", ref(tree, "button Row 0"))])).ok
    assert await app.page.title() == "0"


async def test_frost_read_redirect(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    assert record(start("run")) == 0
    token = issue(capsys)
    assert (await app.act([HOME])).ok
    stop = await app.act([Step("goto", "/redirect"), Step("wait", "text:Missing")], run_id=token)
    assert stop.auth_expired and not stop.steps_completed
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "auth_read" in report and "Uncertain action" not in report and "## C0 BLOCKED" in report


@pytest.mark.parametrize("attribute", ["aria-controls", "aria-owns"])
async def test_ice_portal(app: Harness, attribute: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f"""
    <dialog open><input role="combobox" aria-label="Crystal" {attribute}="ice"
      aria-expanded="true"></dialog>
    <div role="listbox"><button role="option" onclick="document.title='wrong'">Snow</button></div>
    <div id="ice" role="listbox"><button role="option" onclick="document.title='chosen'">Snow</button></div>
    """)
    opener = ref(await app.snapshot(), "combobox Crystal")
    tree = await app.snapshot(scope=opener, find="Snow")
    assert tree.count("option Snow") == 1
    assert (await app.act([Step("click", ref(tree, "option Snow"))])).ok
    assert await app.page.title() == "chosen"
    opener = ref(await app.snapshot(), "combobox Crystal")
    assert (await app.act([Step("click", "role:option:Snow", scope=opener)])).ok
    await app.page.evaluate("document.body.append(document.getElementById('ice').cloneNode(true))")
    opener = ref(await app.snapshot(), "combobox Crystal")
    with pytest.raises(ValueError, match="panel"):
        await app.snapshot(scope=opener, find="Snow")


async def test_frame_scope_ignores_opener_links_on_its_body(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("<iframe></iframe>")
    frame = app.page.frames[-1]
    await frame.set_content("""<body aria-controls="ice">
      <button onclick="document.title='outside'">Thaw</button>
      <div id="ice"><button>Snow</button></div></body>""")
    scope = frame_scopes(await app.snapshot())[-1]
    result = await app.act([Step("check", "role:button:Thaw", "visible", scope)])
    assert result.ok, result.error
    result = await app.act([Step("click", "role:button:Thaw", scope=scope)])
    assert result.ok, result.error
    assert await frame.title() == "outside"
