"""Optional passive API trial on synthetic traffic. See ADR 0020."""

import asyncio
import gzip
import math
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import msgspec
import pytest
from playwright.async_api import Page, Response
from playwright.async_api import Request as NetworkRequest

from browser_harness import Harness
from dokimos.browser.shared import Client, Request
from dokimos.core.config import load_config
from dokimos.core.models import Act, MacroStep, StepResult
from dokimos.surface import build_info
from synthetic_app import serve, system_browser
from test_shared_browser import _NO_START, attached_owner
from test_shared_browser import _close_shared_browser as _close_shared_browser
from test_shared_browser import project as project

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def test_local() -> None:
    async with serve() as url:
        Path(".dokimos/config.toml").write_text(
            f'[app]\nbase_url="{url}"\n[browser]\nexecutable_path="{system_browser()}"\n'
        )
        app = Harness(Path(".dokimos/state.db"), load_config())
        try:
            await app.reset(reload_auth=False)
            assert (await app.act([MacroStep("goto", "/items/1")])).ok
            await measure("local", app.page, app.act, lambda: app.reset(reload_auth=False))
        finally:
            await app.close()


async def test_shared() -> None:
    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)

        async def act(steps: list[MacroStep]) -> StepResult:
            reply = await client.call(Request.tool(Act(steps)))
            assert reply.result and reply.result.ok
            return reply.result

        async def reset() -> None:
            assert not (await client.call(Request("reset"))).error

        try:
            await act([MacroStep("goto", "/items/1")])
            await measure("shared", session.page, act, reset)
        finally:
            client.close()


async def measure(
    host: str,
    page: Page,
    act: Callable[[list[MacroStep]], Awaitable[StepResult]],
    reset: Callable[[], Awaitable[object]],
) -> None:
    counts = 0
    payload = b'"' + b"x" * (2**20) + b'"'
    compressed = gzip.compress(payload)
    assert len(compressed) < 4096 < len(payload)
    late = asyncio.Event()
    mode = "normal"

    async def respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal counts
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            counts += 1
            status, header, body = 200, "", b'{"draft":true}'
            if mode == "late":
                await late.wait()
            elif mode == "redirect" and request.startswith(b"POST "):
                status, header = 303, "Location: /orders/7\r\n"
            elif mode == "gzip":
                header, body = "Content-Encoding: gzip\r\n", compressed
            elif mode == "chunked":
                header = "Transfer-Encoding: chunked\r\n"
                body = f"{len(payload):x}\r\n".encode() + payload + b"\r\n0\r\n\r\n"
            elif mode == "bad":
                body = b"{"
            if mode != "chunked":
                header += f"Content-Length: {len(body)}\r\n"
            header += "Access-Control-Allow-Origin: *\r\nContent-Type: application/json\r\n"
            writer.write(f"HTTP/1.1 {status} Trial\r\n{header}Connection: close\r\n\r\n".encode() + body)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async with await asyncio.start_server(respond, "127.0.0.1", 0) as service:
        url = f"http://127.0.0.1:{service.sockets[0].getsockname()[1]}/orders/7"
        await page.set_content(f"""<button onclick="send()">Save draft</button>
            <script>function send(){{return fetch('{url}',{{method:'POST'}})}}</script>""")
        clicks = [MacroStep("click", "role:button:Save draft")]
        measurements: dict[bool, list[float]] = {False: [], True: []}
        for sample in range(20):
            for enabled, times in measurements.items():
                start = time.perf_counter()
                with watch(page, url, enabled) as found:
                    result = await act(clicks)
                    assert result.ok
                assert counts == 2 * sample + int(enabled) + 1
                times.append((time.perf_counter() - start) * 1000)
                assert list(found.values()) == ([200] if enabled else [])
        assert counts == 40
        for enabled, times in measurements.items():
            ordered = sorted(times)
            size = len(msgspec.json.encode({"status": 200})) if enabled else 0
            print(
                host,
                enabled,
                len(times),
                size,
                *(round(ordered[math.ceil(p * len(times)) - 1], 1) for p in (0.5, 0.95)),
            )
        for mode in ("gzip", "chunked", "bad"):
            with watch(page, url) as found:
                size = await page.evaluate("async () => (await (await send()).arrayBuffer()).byteLength")
            assert list(found.values()) == [200]
            assert size == (1 if mode == "bad" else len(payload))
        mode = "redirect"
        with watch(page, url) as found:
            await page.evaluate("async () => (await send()).status")
        assert list(found.values()) == [0]

        mode = "normal"
        with watch(page, url) as found:
            await page.evaluate("async () => {await Promise.all([send(), send()])}")
        assert list(found.values()) == [200, 200]
        with watch(page, url) as found:
            await page.evaluate("async url => {await fetch(url); await send()}", url)
        assert list(found.values()) == [200]

        mode = "late"
        with watch(page, url) as expired:
            async with page.expect_request(url):
                await page.evaluate("window.pending=send(); void 0")
        with watch(page, url) as fresh:
            late.set()
            await page.evaluate("async () => {await pending}")
        assert list(expired.values()) == [0] and not fresh

        late.clear()
        observed = asyncio.Event()

        async def interrupted() -> None:
            with watch(page, url) as partial:
                async with page.expect_request(url):
                    await page.evaluate("window.pending=send(); void 0")
                observed.set()
                try:
                    await late.wait()
                finally:
                    assert list(partial.values()) == [0]

        task = asyncio.create_task(interrupted())
        await asyncio.wait_for(observed.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with watch(page, url) as fresh:
            late.set()
            await page.evaluate("async () => {await pending}")
        assert not fresh and counts == 51

        late.clear()
        with watch(page, url) as before_reset:
            async with page.expect_request(url):
                await page.evaluate("void send()")
            await reset()
            late.set()
        assert page.is_closed() and list(before_reset.values()) == [0]


@contextmanager
def watch(page: Page, url: str, enabled: bool = True) -> Iterator[dict[NetworkRequest, int]]:
    found: dict[NetworkRequest, int] = {}

    def start(req: NetworkRequest) -> None:
        if req.url == url and req.method == "POST" and not req.redirected_from:
            found[req] = 0

    def response(reply: Response) -> None:
        if reply.request in found and not 300 <= reply.status < 400:
            found[reply.request] = reply.status

    if enabled:
        page.on("request", start)
        page.on("response", response)
    try:
        yield found
    finally:
        if enabled:
            page.remove_listener("request", start)
            page.remove_listener("response", response)
