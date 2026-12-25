import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from dokimos.core.models import MacroStep as Step
from dokimos.surface.cli import main
from report_helpers import record
from synthetic_app import snapshot_id_of
from test_browser_session import HOME, Harness
from test_browser_session import browser as browser
from test_deployment import DECISION, release, report, scope
from test_prerequisites import HEADER, LIVE

pytestmark = pytest.mark.asyncio(loop_scope="module")
CHECK = Step("check", "css:#status", "text=Ready")
PROFILE = dict(
    frequency="Every other update",
    trigger="Independent status update",
    impact="Viewer sees the wrong status",
    independence="Fresh feed number for each independent update",
    threshold=5,
    rationale="Five clean updates would miss a one in two failure about once in 32 runs",
    generation=["#cycle", "1"],
    revision="#revision",
    target=CHECK.target,
    value=CHECK.value,
    visual=False,
)
MARKERS = {k: v for k, v in LIVE.items() if k not in ("identity", "state")}


async def begin(
    browser: Harness,
    capsys: pytest.CaptureFixture[str],
    run: str,
    intent: str = "VERIFY FIX",
    revision: str = "abc",
    profile: dict[str, object] | None = None,
) -> str:
    await browser.reset(reload_auth=False)
    assert (await browser.act([HOME])).ok
    await browser.page.set_content(
        HEADER
        + f"""
        <h1>Orders</h1><span id="revision">{revision}</span>
        <span id="cycle">1</span><button id="status" onclick="document.title='clicked'">Ready</button>
    """
    )
    tree = await browser.snapshot()
    pages = [LIVE["route"]]
    assert record(scope({"C0": []}, intent=intent, pages=pages) | dict(pages=pages), run) == 0
    key = dict(case="C0", attempt=1, revision=revision)
    proof = release(browser, "web", revision, correction="TEST-1")
    decision = dict(live=MARKERS, intermittent=PROFILE | (profile or {}), expected="Status Ready")
    if intent == "VERIFY FIX":
        decision.update(deployment_fix="TEST-1", deployment=proof)
    assert record(DECISION | key | decision, run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", **key, record="orders", snapshot_id=snapshot_id_of(tree)), run) == 0
    return capsys.readouterr().out.strip()


def events(run: str, kind: str) -> list[dict[str, Any]]:
    lines = Path(".dokimos/runs", run, "report.jsonl").read_text().splitlines()
    return [event for _, event in map(json.loads, lines) if event["kind"] == kind]


async def feed(browser: Harness, run: str, count: int, change: str = "", at: int = 0) -> None:
    for number in range(2, count + 1):
        while len(events(run, "began")) < number:
            await asyncio.sleep(0.01)
        update = change if number == (at or count) else ""
        await browser.page.evaluate(f"cycle.innerText='{number}'; {update}")


def assess(run: str, conclusion: str, finding: str = "") -> None:
    last = events(run, "batch")[-1]
    assert (
        record(
            dict(
                kind="assessment",
                case="C0",
                attempt=last["attempt"],
                batch=last["batch"],
                actual="Status mismatch" if conclusion == "contradiction" else "Ready",
                decisive=True,
                explanation="Compared visible status",
                finding=finding,
                match_basis="Same feed and status checkpoint" if finding else "",
                conclusion=conclusion,
            ),
            run,
        )
        == 0
    )


async def test_recurrence_stops_one_local_call_and_preserves_last_clean(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "recurs"
    batch = await begin(browser, capsys, run)
    async with asyncio.timeout(8):
        result, _ = await asyncio.gather(
            browser.act([CHECK], batch),
            feed(browser, run, 4, "document.querySelector('#status').innerText='Wrong'"),
        )
    assert result.check_failed is True
    assert [b["attempt"] for b in events(run, "batch")] == [1, 2, 3, 4]
    assert len({b["batch"] for b in events(run, "batch")}) == 4
    assess(run, "contradiction")
    text = report(capsys, run)
    assert "PASS 0 · FAIL 1 · BLOCKED 0" in text and "3 captures" in text
    assert text == report(capsys, run)
    last = events(run, "observation")[-1]
    final = last["began"]["binding"]["batch"]
    args = [
        "finding",
        "add",
        "--route",
        last["route"],
        "--title",
        "Intermittent feed",
        "--symptom",
        "Status mismatch",
        "--batch",
        final,
        "--trigger",
        str(PROFILE["trigger"]),
    ]
    assert main(argv=args) == 0
    key = capsys.readouterr().out.strip()
    assert main(argv=["finding", "show", key]) == 0
    detail = capsys.readouterr().out
    assert final in detail and last["screenshot"] in detail and "Attempt 4" in detail
    fresh = await begin(browser, capsys, "fixed", revision="def")
    async with asyncio.timeout(8):
        result, _ = await asyncio.gather(browser.act([CHECK], fresh), feed(browser, "fixed", 5))
    assert result.ok
    assess("fixed", "match", key)
    assert "Ticket verdict PASS" in report(capsys, "fixed")
    verify = ["finding", "verify", key, "--run", "fixed", "--trigger", str(PROFILE["trigger"])]
    assert main(argv=verify) == 0
    assert "VERIFIED FIXED" in capsys.readouterr().out
    assert "Ticket verdict FAIL" in report(capsys, run)
    Path(last["last_clean"][1]).chmod(0o400)
    assert main(argv=["finding", "show", key]) == 0
    assert "Evidence unavailable or changed" in capsys.readouterr().out


async def test_no_fresh_sample_is_not_a_recurrence_or_a_fix(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "stale"
    token = await begin(browser, capsys, run)
    result = await browser.act([CHECK], token)
    assert result.error == "Independent sample timed out." and result.screenshot_path
    assess(run, "contradiction")
    text = report(capsys, run)
    assert "Ticket verdict BLOCKED" in text and "wait_timeout" in text
    assert "Symptom not reproduced — fix verification inconclusive" in text
    assert "2 captures" in text and len(events(run, "observation")) == 2
    assert record(DECISION | dict(case="C0", attempt=3), run) == 1
    retry = events(run, "decision")[0] | dict(attempt=3)
    assert record(retry, run) == 1
    assert record(retry | dict(intermittent=PROFILE | dict(generation=["#cycle", "2"])), run) == 0


@pytest.mark.parametrize(
    ("intent", "visual", "threshold"), [("VERIFY FIX", False, 30), ("REPRODUCE", True, 5)]
)
async def test_clean_samples_need_the_predeclared_threshold_and_their_own_images(
    browser: Harness, capsys: pytest.CaptureFixture[str], intent: str, visual: bool, threshold: int
) -> None:
    run = f"clean{threshold}"
    profile: dict[str, object] = dict(visual=visual)
    if threshold == 30:
        profile.update(
            frequency="One in ten",
            impact="Lost orders",
            threshold=threshold,
            rationale="Thirty clean reads leave under five percent chance of missing this rate",
        )
    token = await begin(browser, capsys, run, intent, profile=profile)
    async with asyncio.timeout(20):
        result, _ = await asyncio.gather(browser.act([CHECK], token), feed(browser, run, threshold))
    assert result.ok
    evidence = events(run, "observation")
    assert [e["generation"] for e in evidence] == list(range(1, threshold + 1))
    images = [i for i, e in enumerate(evidence, 1) if e["screenshot"]]
    assert images == (list(range(1, threshold + 1)) if visual else [1, threshold])
    assert len(evidence) == threshold and len(list(Path(".dokimos/runs", run).glob("*.png"))) == len(images)
    assert "Ticket verdict BLOCKED" in report(capsys, run)
    assess(run, "match")
    text = report(capsys, run)
    assert "Ticket verdict PASS" in text and f"## C0 PASS {intent}" in text
    assert f"{threshold}/{threshold} independent observations" in text
    assert ("Symptom not reproduced" in text) == (intent == "REPRODUCE")
    Path(evidence[0]["screenshot"]).chmod(0o400)
    assert "Ticket verdict BLOCKED" in report(capsys, run)


@pytest.mark.parametrize(
    ("run", "change"),
    [
        ("wrong-revision", "revision.innerText='def'"),
        ("wrong-role", "role.innerText='Manager'"),
        ("wrong-agency", "agency.innerText='South'"),
        (
            "passive",
            """
            Object.defineProperty(document.querySelector('#status'), 'innerText', {
                configurable: true,
                get() {
                    delete this.innerText;
                    console.error('sample problem');
                    return this.innerText;
                }
            })
        """,
        ),
    ],
)
async def test_loss_of_independence_stops_and_cannot_be_assessed_as_a_match(
    browser: Harness, capsys: pytest.CaptureFixture[str], run: str, change: str
) -> None:
    token = await begin(browser, capsys, run)
    async with asyncio.timeout(8):
        result, _ = await asyncio.gather(browser.act([CHECK], token), feed(browser, run, 3, change))
    assert len(events(run, "observation")) == 3
    if run == "wrong-agency":
        assert not result.screenshot_path and "safety" in report(capsys, run)
        return
    if run == "passive":
        assert result.evidence and result.evidence["console"] == 1
    assess(run, "match")
    text = report(capsys, run)
    assert "3 captures" in text and "Ticket verdict BLOCKED" in text
    assert "Symptom not reproduced — fix verification inconclusive" in text


async def test_a_safety_stop_at_capture_releases_the_checked_element(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "released"
    token = await begin(browser, capsys, run)
    await browser.page.evaluate("""() => {
        const status = document.querySelector('#status');
        window.checked = new WeakRef(status);
        Object.defineProperty(status, 'innerText', {
            configurable: true,
            get() {
                document.querySelector('#agency').innerText = 'South';
                delete this.innerText;
                return this.innerText;
            }
        });
    }""")
    result = await browser.act([CHECK], token)
    assert "unverified" in str(result.error) and not result.screenshot_path
    assert events(run, "observation")[0]["error"] == "safety"
    await browser.page.evaluate("document.querySelector('#status').remove()")
    # Playwright keeps every element of its latest tree, so replace the tree before collecting.
    await browser.snapshot()
    await browser.page.request_gc()
    assert await browser.page.evaluate("checked.deref() === undefined")


async def test_local_attempts_cannot_use_another_check_or_repeat_a_trigger(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "instructions"
    token = await begin(browser, capsys, run)
    for steps in (
        [CHECK] * 21,
        [Step("check", "css:#status", "visible")],
        [Step("click", "css:#status")],
        [HOME],
        [CHECK, CHECK],
    ):
        with pytest.raises(ValueError, match="Invalid batch"):
            await browser.act(steps, token)
    assert await browser.page.title() == "" and events(run, "began") == []
    async with asyncio.timeout(8):
        result, _ = await asyncio.gather(browser.act([CHECK], token), feed(browser, run, 5))
    assert result.ok
    with pytest.raises(ValueError, match="Invalid batch"):
        await browser.act([CHECK], token)
    assert len(events(run, "observation")) == 5
    assess(run, "contradiction")
    assert "Ticket verdict BLOCKED" in report(capsys, run)


async def test_cannot_shorten_an_intermittent_plan_after_seeing_a_result(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "bind-plan"
    token = await begin(browser, capsys, run)
    await browser.page.evaluate("document.querySelector('#status').innerText='Wrong'")
    assert (await browser.act([CHECK], token)).check_failed is True
    assess(run, "contradiction")
    first = events(run, "decision")[0] | dict(attempt=2)
    for edits in (dict(threshold=1), dict(threshold=2), dict(rationale=""), dict(generation=["#bogus", "2"])):
        assert record(first | dict(intermittent=PROFILE | edits), run) == 1
    assert record(first | dict(intermittent=PROFILE | dict(generation=["#cycle", "2"])), run) == 0
    capsys.readouterr()
    batch = events(run, "batch")[0]
    key = {k: batch[k] for k in ("kind", "case", "record", "revision", "snapshot_id")}
    assert record(key | dict(attempt=2), run) == 0
    fresh = capsys.readouterr().out.strip()
    await browser.page.evaluate("document.querySelector('#status').innerText='Ready'")
    async with asyncio.timeout(8):
        result, _ = await asyncio.gather(browser.act([CHECK], fresh), feed(browser, run, 6))
    assert result.ok
    assess(run, "match")
    assert "Ticket verdict FAIL" in report(capsys, run)


async def test_distinct_accessible_state_keeps_an_image_even_when_status_text_matches(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    run = "distinct"
    token = await begin(browser, capsys, run)

    async with asyncio.timeout(8):
        result, _ = await asyncio.gather(
            browser.act([CHECK], token),
            feed(browser, run, 5, "document.querySelector('#status').disabled=true", at=3),
        )
    assert result.ok
    observed = events(run, "observation")
    assert [i for i, e in enumerate(observed, 1) if e["screenshot"]] == [1, 3, 5]
    assess(run, "match")
    assert "Ticket verdict PASS" in report(capsys, run)
