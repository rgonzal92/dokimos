"""Independent read-only checks in one request, never a replayable plan."""

from pathlib import Path
from typing import Any

import msgspec
import pytest

from dokimos.browser.shared.protocol import Reply
from dokimos.core.models import MacroStep as Step
from dokimos.surface.cli import main
from report_helpers import record
from synthetic_app import snapshot_id_of
from test_browser_session import Harness, frame_scopes, ref
from test_browser_session import browser as browser
from test_intermittent import events
from test_prerequisites import BATCH, DECISION, LIVE
from test_verified import TOP, scope

pytestmark = pytest.mark.asyncio(loop_scope="module")
INVOICE = """<h1>Orders</h1><table><tr><td class="order">Sample</td><td class="state">Pending</td>
<td id="total">40</td><td id="status">Paid</td>
<td><button id="save" onclick="document.title='changed'">Save</button></td></tr></table>"""
RULES = [
    ("Order totals 40", "css:#total", "text=40"),
    ("Paid invoice", "css:#status", "text=Paid"),
    ("Save available", "css:#save", "enabled"),
]


async def prepare(browser: Harness, run: str, rules: list[tuple[str, str, str]]) -> dict[str, Any]:
    await browser.reset(False)
    assert (await browser.act([Step("goto", "/items/1073")])).ok
    await browser.page.set_content(TOP + INVOICE)
    return invoice(await browser.snapshot(), run, rules)


def invoice(
    tree: str, run: str, rules: list[tuple[str, str, str]], problem: str = "", *, origin: str = ""
) -> dict[str, Any]:
    opening: dict[str, Any] = scope()
    opening["criteria"] = [r[0] for r in rules]
    for c, rule in zip(opening["cases"], rules, strict=True):
        c["criteria"] = [rule[0]]
    if problem == "transition":
        opening["cases"][1]["transition"] = True
    if problem == "missing":
        opening["selected"].remove("C2")
    assert record(opening, run) == 0
    live = LIVE | dict(frame_origin=origin, release=["#build", "abc"])
    assert (
        record(
            DECISION
            | dict(
                source="User this run",
                live=live,
                expected=rules[0][0],
                note="Check independent invoice fields in North",
                revision="abc",
            ),
            run,
        )
        == 0
    )
    batch = BATCH | dict(
        frame=frame_scopes(tree)[0] if origin else "",
        row=ref(tree, "row(?!group)"),
        snapshot_id=snapshot_id_of(tree),
    )
    return dict(
        kind="checks",
        batch=batch,
        items=[
            dict(case=f"C{i}", attempt=1, expected=e, target=t, value=v, authorized=True, independent=True)
            for i, (e, t, v) in enumerate(rules)
        ],
    )


def dispatch(data: dict[str, Any], run: str, capsys: pytest.CaptureFixture[str]) -> tuple[str, list[Step]]:
    capsys.readouterr()
    assert record(data, run) == 0
    token = capsys.readouterr().out.strip()
    row = data["batch"]["row"].split(":")[1]
    return token, [Step("check", r["target"], r["value"], row) for r in data["items"]]


@pytest.mark.parametrize("defect", [True, False])
async def test_invoice(browser: Harness, capsys: pytest.CaptureFixture[str], defect: bool) -> None:
    run = f"invoice-{defect}"
    rules = RULES.copy()
    if defect:
        rules[0] = ("Order totals 50", "css:#total", "text=50")
    data = await prepare(browser, run, rules)
    token, steps = dispatch(data, run, capsys)
    snapshot = data["batch"]["snapshot_id"]
    assert "css:#total" not in Path(".dokimos/runs", run, "report.jsonl").read_text()
    assert len(events(run, "decision")) == 1
    result = await browser.act(steps, token, True, snapshot_id=snapshot)
    assert result.ok is not defect, result
    assert msgspec.json.decode(msgspec.json.encode(Reply(result=result)), type=Reply).result == result
    body = msgspec.to_builtins(result)
    checks = body["checks"]
    assert [c["case"] for c in checks] == ["C0", "C1", "C2"]
    assert [c["error"] for c in checks] == ["check_failed" if defect else None, None, None]
    assert len({c["batch"] for c in checks}) == len({c["screenshot"] for c in checks}) == 3
    for kind in ("decision", "batch", "began", "observation"):
        assert len(events(run, kind)) == 3
    for i, (c, o) in enumerate(zip(checks, events(run, "observation"), strict=True)):
        assert c["counts"] == o["counts"] and c["counts"]["console"] == 0
        assert c["screenshot"] == o["screenshot"] and Path(c["screenshot"]).stat().st_size
        assert o["live_checked"]
        assert (
            record(
                dict(
                    kind="assessment",
                    case=c["case"],
                    attempt=1,
                    batch=c["batch"],
                    decisive=True,
                    actual=["40", "Paid", "Save enabled"][i],
                    conclusion="contradiction" if c["error"] else "match",
                ),
                run,
            )
            == 0
        )
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    assert ("## C0 FAIL" if defect else "## C0 PASS") in text
    assert "## C1 PASS" in text and "## C2 PASS" in text
    with pytest.raises(ValueError, match="Never replay"):
        await browser.act(steps, token, True, snapshot_id=snapshot)


@pytest.mark.parametrize(
    "problem", ["transition", "missing", "dependent", "unauthorized", "duplicate", "mismatch", "source"]
)
async def test_incompatible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run = f"denied-{problem}"
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://app.example.test"\n')
    data = invoice("snapshot=s1\ne1 row", run, RULES, problem)
    item = data["items"][1]
    if problem == "dependent":
        item["independent"] = False
    if problem == "unauthorized":
        item["authorized"] = False
    if problem == "duplicate":
        item["case"] = "C0"
    if problem == "mismatch":
        item["expected"] = "Unconfirmed"
    if problem == "source":
        item["source"] = "Old plan"
    assert record(data, run) == 1
    assert "checks.items" in capsys.readouterr().err
    assert not events(run, "began")


async def test_reject_before_any_step(browser: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    run = "rejected"
    data = await prepare(browser, run, RULES)
    token, steps = dispatch(data, run, capsys)
    snapshot = data["batch"]["snapshot_id"]
    for changed in [
        steps[:2],
        steps[::-1],
        [*steps[:2], Step("click", "css:#save")],
        [*steps[:2], msgspec.structs.replace(steps[2], scope=None)],
        [*steps[:2], msgspec.structs.replace(steps[2], value="disabled")],
        [*steps[:2], msgspec.structs.replace(steps[2], target="css:#other")],
    ]:
        with pytest.raises(ValueError, match="Never replay"):
            await browser.act(changed, token, True, snapshot_id=snapshot)
    with pytest.raises(ValueError, match="Never replay"):
        await browser.act(steps, token, False, snapshot_id=snapshot)
    assert not events(run, "began") and await browser.page.title() != "changed"


@pytest.mark.parametrize(
    "change",
    [
        "document.querySelector('.order').textContent='Other'",
        "document.querySelector('tr').replaceWith(document.querySelector('tr').cloneNode(true))",
        "agency.textContent='South'",
        "role.textContent='Admin'",
        "build.textContent='next'",
        "console.error('Unexpected')",
    ],
)
async def test_stop_between_checks(browser: Harness, capsys: pytest.CaptureFixture[str], change: str) -> None:
    import asyncio
    from hashlib import sha256

    run = "switch-" + sha256(change.encode()).hexdigest()[:8]
    data = await prepare(browser, run, RULES)
    token, steps = dispatch(data, run, capsys)

    async def switch() -> None:
        async with asyncio.timeout(5):
            while not events(run, "began"):
                await asyncio.sleep(0.003)
        await browser.page.evaluate(change)

    work = asyncio.create_task(switch())
    result = await browser.act(steps, token, True, snapshot_id=data["batch"]["snapshot_id"])
    await work
    proof = events(run, "observation")
    assert not result.ok and len(proof) == 1 and len(events(run, "decision")) == 1
    assert result.unattempted == ("C1", "C2")
    if "console" in change:
        counts = proof[0]["counts"]
        assert counts["console"] + counts.get("unassigned_console", 0) == 1, counts
    with pytest.raises(ValueError, match="Never replay"):
        await browser.act(steps, token, True, snapshot_id=data["batch"]["snapshot_id"])


async def test_interrupted_check_never_resumes(browser: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    import asyncio

    run = "interrupted-check"
    data = await prepare(browser, run, RULES)
    token, steps = dispatch(data, run, capsys)
    snapshot = data["batch"]["snapshot_id"]
    call = asyncio.create_task(browser.act(steps, token, True, snapshot_id=snapshot))
    async with asyncio.timeout(3):
        while not events(run, "began"):
            await asyncio.sleep(0)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    with pytest.raises(ValueError, match="Never replay"):
        await browser.act(steps, token, True, snapshot_id=snapshot)
    assert len(events(run, "began")) == 1 and not events(run, "observation")
    assert main(argv=["report", run]) == 0
    assert "BLOCKED 3" in capsys.readouterr().out


async def test_interruption_at_each_group_boundary(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    run = "boundaries"
    data = await prepare(browser, run, RULES)
    token, steps = dispatch(data, run, capsys)
    snapshot = data["batch"]["snapshot_id"]
    assert (await browser.act(steps, token, True, snapshot_id=snapshot)).ok
    raw = Path(".dokimos/runs", run, "report.jsonl").read_bytes().splitlines(keepends=True)
    assert len(raw) == 13
    for length in range(4, len(raw) + 1):
        copy = f"prefix-{length}"
        folder = Path(".dokimos/runs", copy)
        folder.mkdir(mode=0o700)
        prefix = b"".join(raw[:length]).replace(b'["boundaries",', b'["' + copy.encode() + b'",')
        prefix = prefix.replace(b'.boundaries"', b"." + copy.encode() + b'"')
        journal = folder / "report.jsonl"
        journal.write_bytes(prefix)
        journal.chmod(0o600)
        assert main(argv=["report", copy]) == 0
        assert "BLOCKED 3" in capsys.readouterr().out
        assert journal.read_bytes() == prefix
        last = json.loads(raw[length - 1])[1]
        if last["kind"] == "batch":
            # A child batch must never accept a fresh standalone request.
            with pytest.raises(ValueError, match="Never replay"):
                await browser.act([steps[1]], last["batch"].replace(run, copy), True, snapshot_id=snapshot)


async def test_capacity_reserves_an_observation_before_dispatch(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    run = "full"
    data = await prepare(browser, run, RULES)
    token, steps = dispatch(data, run, capsys)
    path = Path(".dokimos/runs", run, "report.jsonl")
    lines = path.read_bytes().splitlines(keepends=True)
    assert len(lines) == 3
    # Preserve the same valid journal, with large but permitted notes in its history.
    rows = []
    for i in range(69):
        value = [run, dict(kind="decision", case="C0", attempt=i + 1, note="a" * 60000, rule="Prerequisite")]
        rows.append(msgspec.json.encode(value) + b"\n")
    decision, batch = (json.loads(line) for line in lines[1:])
    decision[1]["attempt"] = batch[1]["attempt"] = batch[1]["checks"][0]["attempt"] = 70
    raw = (
        lines[0] + b"".join(rows) + msgspec.json.encode(decision) + b"\n" + msgspec.json.encode(batch) + b"\n"
    )
    assert 0 < 4 * 1024 * 1024 - len(raw) < 65536
    path.write_bytes(raw)
    assert main(argv=["report", run]) == 0
    with pytest.raises(ValueError, match="Never replay"):
        await browser.act(steps, token, True, snapshot_id=data["batch"]["snapshot_id"])
    assert path.read_bytes() == raw
