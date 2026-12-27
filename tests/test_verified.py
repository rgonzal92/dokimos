"""Read-only workflows through report records and the actual browser."""

import sqlite3
from pathlib import Path

import pytest
from playwright.async_api import Route

from browser_harness import Harness
from browser_harness import browser as browser
from dokimos.core.models import MacroStep as Step
from dokimos.store import db, navigation
from dokimos.surface.cli import main
from report_helpers import record, start
from test_prerequisites import BATCH, DECISION, HEADER, LIVE

pytestmark = pytest.mark.asyncio(loop_scope="module")

ROUTE = "/items/:id"
TOP = HEADER + '<span id="build">abc</span>'
DETAIL = dict(LIVE, identity=None, state=None, release=["#build", "abc"], frame_origin="")
VISIT = dict(live=DETAIL, number=1073, selector="#record", example=1042)


def scope() -> dict[str, object]:
    return start("run") | dict(
        pages=[ROUTE],
        cases=[
            dict(
                id=f"C{i}",
                intent="CHECK BEHAVIOR",
                criteria=["AC1"],
                pages=[ROUTE],
                prerequisites=["Viewer in North"],
                protected=True,
            )
            for i in range(3)
        ],
        selected=["C0", "C1", "C2"],
    )


def mapped(conn: sqlite3.Connection, chain: str = "") -> None:
    with db.write(conn):
        conn.execute("INSERT OR IGNORE INTO repos(repo_id,root,role) VALUES('web','.','frontend')")
        conn.execute("INSERT OR IGNORE INTO indexed_files VALUES('web','a.ts','hash','ts',1,NULL)")
        conn.execute("INSERT OR IGNORE INTO code_nodes VALUES (1,'web','a.ts','component','Items','',1,NULL)")
        conn.execute(
            """INSERT OR REPLACE INTO indexed_files VALUES(
            'web','items.spec.ts','hash','ts',1,'[["/items/1042",["Detail page",1]]]')"""
        )
        page = navigation.ensure_page(conn, ROUTE)
        conn.execute("INSERT OR IGNORE INTO page_nodes VALUES(?,1)", (page,))
        conn.execute("UPDATE pages SET frame_chain=? WHERE page_id=?", (chain, page))
        conn.execute(
            "INSERT OR REPLACE INTO route_samples VALUES(?,?,'playwright',1)", (ROUTE, "/items/1042")
        )


def steps(number: int) -> list[Step]:
    return [
        Step("goto", f"/items/{number}"),
        Step("wait", "css:h1"),
        Step("check", "css:#record", f"text={number}"),
    ]


def issue(run: str, capsys: pytest.CaptureFixture[str], n: int, number: int, **extra: object) -> str:
    assert (
        record(
            DECISION
            | dict(
                rule="Prerequisite",
                attempt=n,
                source="User this run",
                expected=f"Open /items/{number}",
                verified=False,
            ),
            run,
        )
        == 0
    )
    capsys.readouterr()
    visit = VISIT | dict(number=number) | extra
    assert record(BATCH | dict(attempt=n, visit=visit), run) == 0
    return capsys.readouterr().out.strip()


async def test_six_visits(browser: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    run = "visits"
    assert record(scope(), run) == 0
    await browser.reset(False)
    await browser.act([Step("goto", "/items/1")])
    await browser.page.set_content(TOP)
    mapped(browser.conn)

    async def serve(route: Route) -> None:
        number = route.request.url.rsplit("/", 1)[1]
        await route.fulfill(
            content_type="text/html", body=TOP + f'<h1>Orders</h1><b id="record">{number}</b>'
        )

    await browser.page.route("**/items/*", serve)
    images = set()
    for n, number in enumerate([1073, 1042] * 3, 1):
        token = issue(run, capsys, n, number)
        result = await browser.act(steps(number), token, screenshot=True)
        assert (
            result.ok and result.steps_completed == 3 and result.current_url.endswith(f"/items/{number}")
        ), result
        assert result.screenshot_path and Path(result.screenshot_path).read_bytes().startswith(b"\x89PNG")
        images.add(result.screenshot_path)
        assert result.matched_route == ROUTE and result.evidence is not None
    assert len(images) == 6
    assert main(argv=["report", run]) == 0
    assert "## C0 BLOCKED" in capsys.readouterr().out


@pytest.mark.parametrize(
    "problem",
    [
        "agency",
        "role",
        "release",
        "changed",
        "duplicate",
        "wrong",
        "redirect",
        "stale",
        "frame",
        "stale-frame",
        "missing",
    ],
)
async def test_visit_divergence(browser: Harness, capsys: pytest.CaptureFixture[str], problem: str) -> None:
    run = f"visit-{problem}"
    assert record(scope(), run) == 0
    await browser.reset(False)
    await browser.act([Step("goto", "/items/1")])
    before = TOP.replace({"agency": "North", "role": "Viewer", "release": "abc"}.get(problem, "xxx"), "other")
    await browser.page.set_content(before)
    frame = "#content" if "frame" in problem else ""
    live = dict(DETAIL, frame_origin=browser.cfg.app.base_url.rstrip("/") if frame else "")
    mapped(browser.conn, frame)
    token = issue(run, capsys, 1, 1073, frame=frame, live=live)
    if problem == "stale":
        browser.conn.execute("UPDATE route_samples SET updated_ms=2 WHERE source='playwright'")
    reached = []

    async def serve(route: Route) -> None:
        reached.append(route.request.url)
        if problem == "redirect" and len(reached) == 1:
            await route.fulfill(status=302, headers={"location": "/items/1042"})
            return
        top = TOP.replace("abc", "new") if problem == "changed" else TOP
        item = '<b id="record">1073</b>'
        if problem == "wrong":
            item = item.replace("1073", "1042")
        if problem == "missing":
            item = ""
        if problem == "duplicate":
            item *= 2
        body = "<h1>Orders</h1>" + item
        if frame:
            body = '<iframe id="content" src="/detail"></iframe>'
        await route.fulfill(content_type="text/html", body=top + body)

    await browser.page.route("**/items/*", serve)

    async def detail(route: Route) -> None:
        await route.fulfill(content_type="text/html", body='<h1>Orders</h1><b id="record">1073</b>')

    await browser.page.route("**/detail", detail)
    if problem == "stale-frame":
        browser.conn.execute("UPDATE pages SET frame_chain=''")
    result = await browser.act(steps(1073), token, screenshot=True)
    assert result.ok == (problem == "frame"), result
    assert bool(result.current_url) == bool(result.screenshot_path) == result.ok
    if problem in {"agency", "role", "release", "stale", "stale-frame"}:
        assert reached == [] and not result.steps_completed
    else:
        assert len(reached) == 1
        if problem == "redirect":
            assert browser.page.url.endswith("/items/1042") and "diverged" in str(result.error)
    with pytest.raises(ValueError, match="Never replay"):
        await browser.act(steps(1073), token, screenshot=True)


async def test_no_caller_supplied_destination_or_unverified_sample(
    browser: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    await browser.reset(False)
    await browser.act([Step("goto", "/items/1")])
    await browser.page.set_content(TOP)
    mapped(browser.conn)
    run = "route"
    assert record(scope(), run) == 0
    token = issue(run, capsys, 1, 1073)
    for path in (
        "/items/1042",
        "/items/../1073",
        "/items/%2f1073",
        "//localhost/items/1073",
        "/items/1073#x",
        "/items/1073?x",
        "/items/1073/",
        "http://user@localhost/items/1073",
    ):
        with pytest.raises(ValueError, match="Never replay"):
            await browser.act([Step("goto", path), *steps(1073)[1:]], token, screenshot=True)
        assert browser.page.url.endswith("/items/1")
    changes: list[dict[str, object]] = [
        dict(example=99),
        dict(number=-1),
        dict(number="1073"),
        dict(generation=1),
        dict(number=10**10),
        dict(live=dict(DETAIL, release=None)),
        dict(live=dict(DETAIL, route="/:id/:id")),
    ]
    for change in changes:
        assert record(BATCH | dict(visit=VISIT | change), run) == 1
    conn = browser.conn
    with db.write(conn):
        literal = navigation.ensure_page(conn, "/items/1073")
        conn.execute("INSERT INTO page_nodes VALUES(?,1)", (literal,))
    assert record(BATCH | dict(visit=VISIT), run) == 1
    conn.execute("DELETE FROM page_nodes WHERE page_id=?", (literal,))
    conn.execute("UPDATE route_samples SET source='browser'")
    conn.execute("UPDATE indexed_files SET module_json=NULL WHERE rel_path='items.spec.ts'")
    assert record(BATCH | dict(visit=VISIT), run) == 1
