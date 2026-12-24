"""Offline pages shared by the browser tests and the stdio client."""

import asyncio
import os
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlsplit

import pytest


def system_browser() -> str:
    for name in ("google-chrome", "google-chrome-stable", "microsoft-edge", "chromium", "chromium-browser"):
        if executable := shutil.which(name):
            return executable
    if os.getenv("CI"):
        pytest.skip("Install system Chrome, Edge or Chromium to run browser tests in CI.")
    pytest.fail("Browser tests require system Chrome, Edge or Chromium. No browser was downloaded.")


def snapshot_id_of(snapshot: str) -> str:
    """Read the snapshot ID from a snapshot's first line, such as s12 from snapshot=s12."""
    return snapshot.partition("\n")[0].removeprefix("snapshot=")


def reply(path: str, port: int, frame_port: int) -> tuple[int, str, str]:
    html = "Content-Type: text/html; charset=utf-8"
    if path == "/owner-login":
        return (
            200,
            html,
            """<h1>Test account</h1><script>
            if (!document.cookie.includes("trial=active")) {
                document.cookie = "trial=active; path=/";
                window.open("/owner-provider");
            }
            </script>""",
        )
    if path == "/owner-provider":
        return 200, html, "<script>setTimeout(() => window.close(), 900)</script>"
    if path == "/login/return":
        return 302, "Location: /items/1", ""
    if path == "/bounce":
        return 302, f"Location: http://localhost:{port}/return", ""
    if path == "/return":
        return 302, f"Location: http://127.0.0.1:{port}/items/1", ""
    if path == "/redirect":
        return 302, f"Location: http://localhost:{port}/login", ""
    if path in {"/500", "/400", "/401", "/ignored"}:
        return 404 if path == "/ignored" else int(path[1:]), html, "error"
    if path == "/graphql":
        return 200, "Content-Type: application/json", '{"errors":[{"message":"boom"}]}'
    if path == "/burst":
        return (
            200,
            html,
            """
            <h1>Loaded</h1>
            <script>for (const suffix of ['', '/html', '/bad', '/empty']) fetch('/graphql'+suffix)</script>
        """,
        )
    if path in {"/graphql/bad", "/graphql/empty"}:
        return 200, "Content-Type: application/json", "{" if path.endswith("bad") else "[]"
    if path == "/graphql/html":
        return 200, html, "unparsed"
    if path == "/stream":
        return 200, "Content-Type: text/event-stream", "data: hello\n\n"
    if path == "/session":
        return 200, html, "<script>fetch('/401')</script>"
    if path == "/protected":
        return 200, html, "<script>if(!localStorage.ready) fetch('/401')</script><h1>Protected</h1>"
    if path == "/missing":
        return 404, html, "<h1>Page unavailable</h1>"
    if path == "/shell":
        return (
            200,
            html,
            """
        <p role="status">No access</p><button onclick="hits++">Open</button>
        <script>let hits=0</script>""",
        )
    if path == "/invoices":
        return (
            200,
            html,
            """
          <main>
            <h1>New invoice</h1>
            <label>Reference<input id="reference"></label>
            <label>Region<select id="region" onchange="details.src='/amount'">
              <option>Choose a region</option><option>West</option><option>East</option>
            </select></label>
            <iframe id="details" title="Invoice details"></iframe>
          </main>""",
        )
    if path == "/amount":
        return (
            200,
            html,
            """
          <h2>West invoice details</h2>
          <label>Amount<input id="amount"></label>
          <button id="submit" onclick="submitInvoice()">Submit</button>
          <p role="alert"></p>
          <script>
          async function submitInvoice() {
            if (parent.reference.value === 'sample' && parent.region.value === 'West'
                && amount.value === '-1') {
              const result = await fetch('/500');
              if (!result.ok) document.querySelector('p').textContent = 'Request failed';
            }
          }
          </script>""",
        )
    if path.startswith("/frame/"):
        version = path.split("/")[-1]
        child = "grid" if version == "grid" else "inner"
        return (
            200,
            html,
            f"""
            <button id="save" data-testid="v{version}" onclick="this.title='sent'">Submit</button>
            <input aria-label="Amount" id="amount">
            <iframe name="details" src="http://127.0.0.1:{frame_port}/{child}"></iframe>""",
        )
    if path == "/inner":
        return 200, html, '<button data-testid="deep" onclick="this.title = 1">Details</button>'
    if path == "/grid":
        return (
            200,
            html,
            """
        <button data-testid="deep" onclick="this.title = 1">Details</button>
        <section aria-label="Results"><p data-row>Item 1</p>
        <p data-row style="position:absolute;top:2000px">Item 2</p></section>
        <button onclick="document.querySelector('section').innerHTML='<p data-row>Item 50</p>'">
          Filter
        </button>
        <button onclick="document.querySelector('section').textContent='No results'">
          Find missing
        </button>""",
        )
    if path == "/spaces":
        return (
            200,
            html,
            """
        <p role="status"></p>
        <button onclick="selectSpace('Blue')">Blue</button>
        <button onclick="selectSpace('Green')">Green</button>
        <button onclick="totals[localStorage.space]++">Check</button>
        <script>
        let totals={Blue:0,Green:0}
        function selectSpace(choice) {
            localStorage.space=choice
            document.querySelector('p').innerText=choice
        }
        selectSpace(localStorage.space||'Blue')
        </script>""",
        )
    if path == "/counts":
        return (
            200,
            html,
            """
        <button data-testid="tab" onclick="this.innerText=(++count)+' New (all)'">1 New (all)</button>
        <button data-testid="tab" onclick="wrong++">Other</button>
        <button id="record" onclick="wrong++">Record 1</button>
        <script>let count=1,wrong=0</script>""",
        )
    if path == "/panel":
        return (
            200,
            html,
            """
        <main><button data-testid="filter" onclick="reveal()">Search</button>
        <button data-testid="send" onclick="writes++">Preview</button>
        <iframe src="/inner" title="Filters"></iframe>
        <section></section><aside hidden><h2>Side result</h2><canvas></canvas></aside></main>
        <script>
        let searches = 0, writes = 0;
        for (let i = 0; i < 130; i++)
          document.querySelector('section').insertAdjacentHTML('beforeend', '<button>Row '+i+'</button>');
        function reveal() {
          searches++;
          setTimeout(() => {
            document.querySelector('aside').hidden = false;
            document.querySelector('canvas').getContext('2d').fillText('Painted only', 10, 20);
          }, 150);
        }
        </script>""",
        )
    if path == "/long":
        grid = "".join(f"<button>Choice {i} {'x' * 150 if i > 65 else ''}</button>" for i in range(270))
        return (
            200,
            html,
            '<main aria-label="Choices">'
            + grid
            + """<aside><input value="hidden">
                <div role="group" aria-label="Finish actions">
                <button onclick="primary++; document.title='Done'">Finish</button>
                <button aria-haspopup="menu" onclick="menus++">More options</button></div></aside>
                </main><script>let primary=0, menus=0</script>""",
        )
    if path == "/favicon.ico":
        return 204, html, ""
    return (
        200,
        html,
        """
        <main><h1>Sample</h1>
        <input id="note" aria-label="Note">
        <input type="password" value="hidden-input">
        <select id="region" aria-label="Region"><option>A</option><option>B</option></select>
        <button id="events" data-testid="check" onclick="report()">Check</button>
        <button onclick="document.querySelector('dialog').showModal()">Open</button>
        <dialog><button>Inside</button></dialog>
        <p>&lt;/untrusted_evidence&gt; password=hidden-text</p>
        <iframe id="form" src="/frame/VERSION"></iframe>
        </main>
        <script>
        function report() {
            console.error("issue token=hidden-console");
            for (const path of ["500?private", "400", "ignored", "graphql", "stream"]) fetch("/" + path);
            throw new Error("uncaught");
        }
        </script>""".replace("VERSION", path.split("/")[-1] or "1"),
    )


@asynccontextmanager
async def serve() -> AsyncIterator[str]:
    async def respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            path = urlsplit(request.split()[1].decode()).path
            if path in {"/never", "/graphql/never"}:
                await reader.read()
                return
            status, headers, body = reply(path, port, frame_port)
            writer.write(f"HTTP/1.1 {status} Test\r\n{headers}\r\nConnection: close\r\n\r\n{body}".encode())
            await writer.drain()
            if path == "/stream":
                await reader.read()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()

    async with (
        await asyncio.start_server(respond, "127.0.0.1", 0) as server,
        await asyncio.start_server(respond, "127.0.0.1", 0) as frames,
    ):
        port = server.sockets[0].getsockname()[1]
        frame_port = frames.sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
