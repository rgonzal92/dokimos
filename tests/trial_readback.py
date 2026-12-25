"""Offline readback trial. Run explicitly with pytest -qs tests/trial_readback.py."""

import asyncio
import gzip
from collections import Counter
from contextlib import suppress

import pytest
from playwright.async_api import async_playwright

from synthetic_app import system_browser

FETCH = """
async path => {
  try {
    const reply = await fetch(path, {mode:'same-origin', credentials:'same-origin',
      cache:'no-store', redirect:'error',
      signal:path==='/cancel'?AbortSignal.abort():AbortSignal.timeout(3000)});
    if (!reply.ok || reply.headers.has("Age") || reply.headers.has("Retry-After")) return "refused";
    const stream = reply.body.getReader({mode:'byob'});
    let size = 0, text = '';
    const decoder = new TextDecoder();
    while (true) {
      const {done, value} = await stream.read(new Uint8Array(4097-size));
      if (done) return text === 'approved account' ? 'match' : 'refused';
      size += value.byteLength;
      if (size > 4096) {
        await stream.cancel();
        return 'overflow';
      }
      text += decoder.decode(value, {stream:true});
    }
  } catch { return 'refused'; }
}
"""


@pytest.mark.asyncio
async def test_isolated_get() -> None:
    counts: Counter[str] = Counter()
    account = b"approved account"
    compressed = gzip.compress(b"x" * 1_048_576)
    assert len(compressed) < 4096

    async def respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        used = False
        try:
            while line := await reader.readline():
                path = line.decode().split()[1]
                await reader.readuntil(b"\r\n\r\n")
                counts[path] += 1
                if path == "/retry" and used and counts[path] == 1:
                    return
                used = True
                header, body = b"200 OK\r\n", account
                if path == "/":
                    header += b"Content-Type: text/html\r\n"
                    body = b"<link rel=icon href=data:,><p>approved account</p>"
                elif path == "/expired":
                    header = b"401 Unauthorized\r\n"
                elif path == "/wrong":
                    body = b"wrong record"
                elif path in ("/stale", "/pending"):
                    body = b"previous revision"
                    header += b"Age: 300\r\n" if path == "/stale" else b"Retry-After: 1\r\n"
                elif path == "/large":
                    header += b"Content-Encoding: gzip\r\n"
                    body = compressed
                elif path == "/redirect":
                    header = b"302 Found\r\nLocation: /destination\r\n"
                writer.write(b"HTTP/1.1 " + header + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()

    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server, async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=system_browser())
        try:
            page = await browser.new_page()
            await page.goto(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/")
            cdp = await page.context.new_cdp_session(page)
            frame = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
            world = await cdp.send("Page.createIsolatedWorld", {"frameId": frame})

            async def read(path: str) -> str:
                result = await cdp.send(
                    "Runtime.evaluate",
                    {
                        "contextId": world["executionContextId"],
                        "expression": f"({FETCH})('{path}')",
                        "returnByValue": True,
                        "awaitPromise": True,
                    },
                )
                return str(result["result"]["value"])

            assert await read("/order") == "match"
            outcome = await read("/retry")
            print(browser.version, outcome, counts)
            assert counts["/order"] == 1
            assert counts["/retry"] == 2
            assert outcome == "match"
            assert await read("/redirect") == "refused"
            assert counts["/redirect"] == 1 and counts["/destination"] == 0
            assert await read("/large") == "overflow"
            assert counts["/large"] == 1
            for path in ("/expired", "/wrong", "/stale", "/pending", "/cancel"):
                assert await read(path) == "refused"
                assert counts[path] == (0 if path == "/cancel" else 1)
            account = b"changed account"
            assert await page.locator("p").inner_text() == "approved account"
            assert await read("/order") == "refused"
            assert counts["/order"] == 2
        finally:
            await browser.close()
