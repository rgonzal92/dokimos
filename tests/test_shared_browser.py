"""Shared browser policy and protocol. No detached Chrome on developer machines."""

import asyncio
import errno
import os
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import msgspec
import pytest
import pytest_asyncio
from playwright.async_api import BrowserContext, Route, async_playwright

from diagnostics import check_offline_status
from dokimos.browser import auth
from dokimos.browser.shared import Client, Request, owner, registry
from dokimos.browser.shared import protocol as shared
from dokimos.browser.shared.owner import LOGIN, PRIOR, RESET
from dokimos.browser.shared.protocol import Hello
from dokimos.browser.shared.registry import BUSY, Identity, Process, Record, Registry
from dokimos.core.config import App, Browser, WorkspaceConfig, load_config
from dokimos.core.files import personal_storage
from dokimos.core.models import Act, MacroStep, Reset, Snapshot
from dokimos.surface import build_info, mcp_server
from mcp_client import connect, plugin_command
from profile_lock import simulated_lock
from synthetic_app import serve, snapshot_id_of, system_browser

SETTINGS = Path(".dokimos/config.toml")
CONFIG = '[app]\nbase_url="{}"\n[browser]\nshared=true\nheadless=false\n'


@pytest.fixture(autouse=True)
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / ("home" * 25)
    home.mkdir(mode=0o700)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("HOME", str(home))
    for key in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "XDG_DATA_HOME"):
        folder = home / key
        folder.mkdir(mode=0o700)
        monkeypatch.setenv(key, str(folder))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    SETTINGS.parent.mkdir(mode=0o700)
    SETTINGS.write_text(CONFIG.format("http://127.0.0.1:1"))


@contextmanager
def registered(reg: Registry, cfg: WorkspaceConfig) -> Iterator[Record]:
    record = Record(Identity.current(cfg, "build"), Process.read(os.getpid()))
    with reg.gate() as lock:
        assert lock is not None
        reg.publish(record)
        try:
            yield record
        finally:
            reg.forget()


def test_profile_and_offline_status() -> None:
    cfg = load_config()
    normal = WorkspaceConfig(cfg.app)
    assert not normal.browser.shared
    assert auth.profile_id(cfg) != auth.profile_id(normal)

    def check(expected: str) -> None:
        check_offline_status("shared", expected)
        assert not Registry().lock.exists()

    check("MISSING")
    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); from dokimos.surface.cli import main; "
        "assert main(argv=['auth', 'status']) == 1; "
        "assert 'subprocess' not in sys.modules; "
        "main(argv=['doctor']); "
        "assert not {'asyncio', 'playwright', 'dokimos.browser.shared'} & sys.modules.keys(); "
        "import dokimos.browser.shared.protocol; "
        "assert 'playwright' not in sys.modules"
    )
    subprocess.run(  # noqa: S603 - this interpreter and checkout, fixed probe
        [sys.executable, "-IB", "-c", probe, Path(auth.__file__).parents[2]], check=True, capture_output=True
    )
    assert not (personal_storage(create=True) / "profiles").exists()
    with auth.profile(cfg, True) as path:
        check("BUSY")
        with auth.profile(normal, True) as other:
            assert path != other
    check("UNCHECKED")
    with simulated_lock(path, "inert-test-marker") as marker:
        check("LOCK_PRESENT")
        with auth.profile(normal) as other:
            assert other != path and marker.is_symlink()


@pytest.mark.asyncio(loop_scope="module")
async def test_unsupported_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPLAY", ":98")
    monkeypatch.setenv("WSL_INTEROP", "synthetic")
    cfg = load_config()
    start = AsyncMock()
    host_port = shared.HostPort(start_owner=start)
    with patch.object(asyncio, "open_unix_connection") as attach:
        for request in (Request("login"), Request("status"), Request("snapshot")):
            with pytest.raises(ValueError, match=auth.WSL):
                await Client(cfg, host=host_port).call(request)
        server = mcp_server.Server(owner.DATABASE)
        reply = await server.call(Reset())
        assert reply["isError"] and auth.WSL in str(reply)
        assert not (personal_storage(create=True) / "profiles").exists() and not Registry().lock.exists()
        monkeypatch.delenv("WSL_INTEROP")
        no_root = shared.HostPort(
            start_owner=start, check_host=lambda c: auth.require_native(c, read_proc=lambda _: "no root info")
        )
        with pytest.raises(ValueError, match=auth.UNAVAILABLE):
            await Client(cfg, host=no_root).call(Request("login"))
        wsl_proc = shared.HostPort(
            start_owner=start,
            check_host=lambda c: auth.require_native(
                c, read_proc=lambda _: "Linux Microsoft WSL2 root=UUID=test"
            ),
        )
        with pytest.raises(ValueError, match=auth.WSL):
            await Client(cfg, host=wsl_proc).call(Request("login"))
        start.assert_not_called()
        attach.assert_not_called()
    ok_proc = MagicMock(return_value="root=UUID=test")
    auth.require_native(cfg, read_proc=ok_proc)
    with pytest.raises(ValueError, match="headless=false"):
        auth.require_native(WorkspaceConfig(cfg.app, Browser(shared=True)), read_proc=ok_proc)
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(ValueError, match="display"):
        auth.require_native(cfg, read_proc=ok_proc)
    assert ok_proc.call_count == 3


@pytest.mark.asyncio(loop_scope="module")
async def test_uncertain_start_and_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPLAY", ":98")
    cfg = load_config()
    reg = Registry()
    release = Request("release")
    start = AsyncMock()
    no_start = shared.HostPort(start_owner=start)
    assert "No registered" in (await Client(None, host=no_start).call(release)).text
    with reg.gate(), pytest.raises(ValueError, match="BUSY"):
        await Client(None, host=no_start).call(release)
    with pytest.raises(ValueError, match="MISSING"):
        await Client(cfg, host=no_start).call(Request("status"))
    with auth.profile(cfg, True) as path:
        with pytest.raises(ValueError, match="BUSY"):
            await Client(cfg, host=no_start).call(Request("status"))
    with simulated_lock(path, "fixture") as marker:
        with pytest.raises(ValueError, match="LOCK_PRESENT"):
            await Client(cfg, host=no_start).call(Request("status"))
        assert marker.readlink() == Path("fixture")
    record = Record(Identity.current(cfg, "build"), Process.read(os.getpid()))
    for observed in (True, False):
        reg.publish(msgspec.structs.replace(record, chrome_exit_observed=observed))
        before = reg.record.read_bytes()
        for client, req in (
            (Client(cfg, host=no_start), Request("login")),
            (Client(None, host=no_start), release),
        ):
            with pytest.raises(ValueError, match="LOCK_PRESENT"):
                await client.call(req)
        assert reg.record.read_bytes() == before
        reg.forget()
        reg = Registry()
    with socket.socket(socket.AF_UNIX) as sock, reg.address() as address:
        sock.bind(address)
        with pytest.raises(ValueError, match="LOCK_PRESENT"):
            await Client(None, host=no_start).call(release)
        assert reg.socket.exists()
    reg.socket.unlink()
    start.assert_not_called()


@pytest.mark.asyncio(loop_scope="module")
async def test_racing_starts_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPLAY", ":98")
    cfg = load_config()
    claimed = asyncio.Event()

    async def stall(lock: int, hello: Hello, _root: Path) -> None:
        assert lock >= 0 and hello.challenge
        claimed.set()
        await asyncio.Event().wait()

    start = AsyncMock(side_effect=stall)
    host_port = shared.HostPort(start_owner=start, startup_timeout=0.25)
    first = asyncio.create_task(Client(cfg, host=host_port).call(Request("login")))
    await asyncio.wait_for(claimed.wait(), 1)
    with pytest.raises(ValueError, match="BUSY"):
        await Client(cfg, host=host_port).call(Request("login"))
    with pytest.raises(ValueError, match="Never replay"):
        await first
    assert start.await_count == 1
    reg = Registry()
    with reg.gate() as fd:
        assert fd is not None and not (reg.root / "profiles").exists()


@pytest.mark.asyncio(loop_scope="module")
async def test_wire_refuses_incomplete_or_oversized_messages() -> None:
    cfg = load_config()
    reg = Registry()
    chrome = owner.PlaywrightChrome()
    host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, "build")), 0, chrome=chrome)
    for data in (b'{"project":', b"x" * 500 + b"\n", b'{"extra":"hidden"}\n'):
        first, second = socket.socketpair()
        with first, second:
            reader = asyncio.StreamReader(limit=256)
            reader.feed_data(data)
            reader.feed_eof()
            writer = MagicMock()
            writer.get_extra_info.return_value = first
            await host.handle(reader, writer)
            writer.write.assert_not_called()
            writer.close.assert_called_once()
            assert host.stopped() == RESET and not chrome.attempted


def test_shared_config_and_doctor(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface import cli

    monkeypatch.setenv("WSL_INTEROP", "fixture")
    assert cli.main(argv=["doctor"]) == 1
    assert auth.WSL in capsys.readouterr().out and not Registry().lock.exists()
    monkeypatch.delenv("WSL_INTEROP")
    monkeypatch.setenv("DISPLAY", ":98")
    cfg = load_config()
    reg = Registry()
    host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, "build")), 0)
    for change in (
        SETTINGS.read_text().replace("headless=false", "headless=true"),
        CONFIG.format("https://app.example.test"),
        SETTINGS.read_text().replace("shared=true", "shared=false"),
    ):
        SETTINGS.write_text(change)
        with pytest.raises(ValueError, match="release"):
            host.settings(Request("snapshot"), True)
    SETTINGS.write_text("invalid")
    assert host.settings(Request("act"), True) == cfg
    for req in (Request("reset"), Request("status"), Request("login")):
        with pytest.raises(ValueError, match="config.toml"):
            host.settings(req, True)
    with pytest.raises(ValueError, match="config.toml"):
        host.settings(Request("snapshot"), False)
    assert cli.main(argv=["browser", "release"]) == 0
    assert "No registered" in capsys.readouterr().out


def test_registry_permissions_and_replacement() -> None:
    reg = Registry()
    start = Path.cwd()
    with registered(reg, load_config()) as record:
        assert reg.read() == record
        assert stat.S_IMODE(reg.record.stat().st_mode) == 0o600
        with reg.gate() as fd:
            assert fd is None
        with reg.listen() as sock, reg.address() as address:
            assert len(os.fsencode(reg.socket)) > 108
            assert sock.family == socket.AF_UNIX and len(address) < 108
            assert reg.socket.stat().st_mode == stat.S_IFSOCK | 0o600
            reg.socket.chmod(0o666)
            with pytest.raises(ValueError, match="LOCK_PRESENT"):
                reg.check_socket()
            reg.socket.chmod(0o600)
        assert not reg.socket.exists() and Path.cwd() == start
        reg.publish(msgspec.structs.replace(record, chrome=record.owner))
        assert reg.read().chrome == record.owner
        reg.record.chmod(0o644)
        with pytest.raises(ValueError, match="LOCK_PRESENT"):
            reg.read()
        reg.record.chmod(0o600)
        original = reg.record.rename(reg.root / "saved")
        reg.record.symlink_to(original)
        with pytest.raises(ValueError, match="LOCK_PRESENT"):
            reg.forget()
        assert reg.record.is_symlink()
        reg.record.unlink()
        original.rename(reg.record)
    reg.lock.unlink()
    reg.lock.symlink_to(SETTINGS.absolute())
    with pytest.raises(OSError, match=rf"\[Errno {errno.ELOOP}\]"), reg.gate():
        pytest.fail("linked lock accepted")
    assert load_config().browser.shared


@pytest.mark.parametrize("setting", ["settle_timeout_seconds=6", "wait_timeout_seconds=9"])
def test_a_changed_wait_limit_needs_a_new_owner(setting: str) -> None:
    running = Identity.current(load_config(), "build")
    SETTINGS.write_text(SETTINGS.read_text() + setting + "\n")
    assert Identity.current(load_config(), "build") != running


def test_handshake_and_foreign_peer() -> None:
    cfg = load_config()
    ident = Identity.current(cfg, "build")
    reg = Registry()
    real = Hello(reg.project, ident, "one-use")
    host = owner.Owner(reg, cfg, real, os.getpid())
    for key in ("project", "profile", "settings", "build", "protocol"):
        altered = msgspec.structs.replace(ident, **{key: 2 if key == "protocol" else "other"})
        with pytest.raises(ValueError, match="release"):
            host.authenticate(os.getpid(), Hello(reg.project, altered))
    for bad, message in (
        (Hello("wrong", ident), "LOCK_PRESENT"),
        (Hello(reg.project, ident, protocol=20), "LOCK_PRESENT"),
        (Hello(reg.project, None), "BUSY"),
    ):
        with pytest.raises(ValueError, match=message):
            host.authenticate(os.getpid(), bad)
    with pytest.raises(ValueError, match="BUSY"):
        host.authenticate(os.getpid() + 1, real)
    host.authenticate(os.getpid(), real)
    with pytest.raises(ValueError, match="LOCK_PRESENT"):
        host.authenticate(os.getpid(), real)
    host.authenticate(os.getpid(), Hello(reg.project, None))
    first, second = socket.socketpair()
    with first, second:
        assert registry.peer(first) == os.getpid()
        with pytest.raises(ValueError, match="LOCK_PRESENT"):
            registry.peer(second, getuid=lambda: os.getuid() + 1)


@pytest.mark.asyncio(loop_scope="module")
async def test_shipped_bootstrap_without_installed_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Authenticate once, then disconnect *before* sending any browser request."""
    root = Path(__file__).resolve().parents[1]
    plugin = tmp_path / "plugin copy"
    for directory in ("lib", "scripts", ".claude-plugin", "skills", "hooks"):
        shutil.copytree(root / directory, plugin / directory, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("uv.lock", "pyproject.toml", ".mcp.json"):
        shutil.copy(root / name, plugin / name)
    python = tmp_path / "runtime/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(Path(sys.executable).resolve())
    (python.parents[1] / "pyvenv.cfg").write_text(
        f"home = {python.resolve().parent}\ninclude-system-site-packages = false\n"
    )
    site = python.parents[1] / f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    site.mkdir(parents=True)
    installed = Path(msgspec.__file__).parent.parent
    for package in ("msgspec", "pyee", "greenlet", "playwright", "typing_extensions.py", "blake3"):
        (site / package).symlink_to(installed / package)
    Path("dokimos.py").write_text("raise AssertionError('project import')")
    subprocess.run(  # noqa: S603 - isolated throwaway interpreter with only dependency links
        [python, "-IB", "-c", "import importlib.util; assert not importlib.util.find_spec('dokimos')"],
        check=True,
    )
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setenv("DISPLAY", ":98")
    monkeypatch.setenv("FAKE_CLIENT_SECRET", "fixture")
    reg = Registry()
    client = Client(load_config(), build_info(plugin), plugin_root=plugin / "lib")
    try:
        async with asyncio.timeout(8):
            assert await client._connect(reg, Request("login"))
        record = reg.read()
        assert not record.chrome and record.owner.pid != os.getpid()
        env = Path(f"/proc/{record.owner.pid}/environ").read_bytes()
        assert b"FAKE_CLIENT_SECRET=" not in env and b"DISPLAY=:98" in env
        assert not (reg.root / "profiles").exists()
    finally:
        client.close()
    async with asyncio.timeout(5):
        while reg.record.exists() or reg.socket.exists():
            await asyncio.sleep(0.02)
        # The owner releases the project lock last, after removing its socket.
        while True:
            with reg.gate() as lock:
                if lock is not None:
                    break
            await asyncio.sleep(0.01)


def test_browser_pin_requires_exact_descendant_and_profile(tmp_path: Path) -> None:
    for flag in ("--test-fixture", "--no-sandbox", "--remote-debugging-port=0", "--type=renderer"):
        with subprocess.Popen(  # noqa: S603 - synthetic process that exits on EOF
            [sys.executable, "-IB", "-c", "input()", f"--user-data-dir={tmp_path}", flag],
            stdin=subprocess.PIPE,
        ) as child:
            try:
                with pytest.raises(ValueError, match="LOCK_PRESENT"):
                    owner.pin_browser(child.pid, tmp_path / "other")
                if flag == "--test-fixture":
                    process, handle = owner.pin_browser(child.pid, tmp_path)
                    os.close(handle)
                    assert process.pid == child.pid and process.parent == os.getpid()
                else:
                    with pytest.raises(ValueError, match="LOCK_PRESENT"):
                        owner.pin_browser(child.pid, tmp_path)
            finally:
                child.communicate(input=b"\n", timeout=2)


class InProcessChrome:
    """In-process headless ChromePort for exercising Owner without detached Chrome."""

    def __init__(self, context: BrowserContext) -> None:
        self._context = context
        self._attempted = False

    @property
    def attempted(self) -> bool:
        return self._attempted

    async def launch(
        self,
        cfg: WorkspaceConfig,
        profile: Path,
        *,
        on_pinned: Callable[[Process], None],
        on_stop: Callable[[], None],
    ) -> BrowserContext:
        self._attempted = True
        return self._context

    async def close(self, *, on_unresolved: Callable[[], None]) -> bool:
        return True


class _HostSession:
    def __init__(self, host: owner.Owner, context: BrowserContext) -> None:
        self.host = host
        self.context = context

    @property
    def page(self) -> Any:
        return self.context.pages[0]


_SHARED: dict[str, Any] = {}


@pytest_asyncio.fixture(scope="module", autouse=True, loop_scope="module")
async def _close_shared_browser() -> AsyncIterator[None]:
    yield
    if chromium := _SHARED.pop("browser", None):
        await chromium.close()
    if pw := _SHARED.pop("pw", None):
        await pw.stop()


def _shared_temp_driver() -> auth.BrowserDriver:
    @asynccontextmanager
    async def open_context(
        cfg: WorkspaceConfig, path: Path | str, headless: bool
    ) -> AsyncIterator[BrowserContext]:
        assert not path and headless
        if "browser" not in _SHARED:
            pw = await async_playwright().start()
            _SHARED["pw"] = pw
            _SHARED["browser"] = await pw.chromium.launch(executable_path=system_browser(), headless=True)
        opts = auth.launch_options(cfg, headless=True)
        async with await _SHARED["browser"].new_context(viewport=opts["viewport"]) as ctx:
            yield ctx

    return auth.BrowserDriver(open_context=open_context)


@pytest_asyncio.fixture(loop_scope="module")
async def host_page() -> AsyncIterator[tuple[owner.Owner, BrowserContext, list[Callable[..., Any]]]]:
    # Use an ordinary, in-process temporary browser to exercise Owner page logic, not a detached launch.
    verifier: list[Callable[..., Any]] = [auth.verify_page]

    async def verify(page: Any, app: App) -> str:
        return str(await verifier[0](page, app))

    async with serve() as url:
        SETTINGS.write_text(CONFIG.format(url))
        cfg = load_config()
        temporary = WorkspaceConfig(App(url), Browser(executable_path=system_browser()))
        async with auth.browser_page(temporary, "", True, driver=_shared_temp_driver()) as tab:
            reg = Registry()
            host = owner.Owner(
                reg,
                cfg,
                Hello(reg.project, Identity.current(cfg, build_info())),
                0,
                chrome=InProcessChrome(tab.context),
                env=owner.OwnerEnv(verify_page=verify),
            )
            with reg.gate(), host.resources:
                reg.publish(host.record)
                await host.start_page(True, print)
                try:
                    yield host, tab.context, verifier
                finally:
                    await host.shutdown()


def act(*steps: MacroStep) -> Request:
    return Request.tool(Act(list(steps)))


@pytest.mark.asyncio(loop_scope="module")
async def test_swap_stops_and_prior_activity() -> None:
    async with attached_owner() as session:
        host, context = session.host, session.context
        a = Client(host.cfg, build_info(), host=_NO_START)
        b = Client(host.cfg, build_info(), host=_NO_START)
        try:
            await a.call(act(MacroStep("goto", "/items/1")))
            await session.page.evaluate(
                "console.error('synthetic'); reportError(new Error('synthetic')); alert('synthetic')"
            )
            await session.page.evaluate("document.cookie='session=ok; path=/'")
            for path in ("/never", "/graphql/never"):
                async with session.page.expect_request("**" + path):
                    await session.page.evaluate("path => void fetch(path)", path)
            a.close()
            await detached(host)
            snapshot = await b.call(Request("snapshot"))
            assert snapshot.text.endswith(
                PRIOR + "incomplete_requests=2 unassigned_console=1 unassigned_dialog=1 "
                "unassigned_graphql=1 unassigned_page=1"
            )
            assert "synthetic" not in snapshot.text
            assert PRIOR not in (await b.call(Request("snapshot"))).text
            await context.new_page()
            assert "Popup" in (await b.call(Request("snapshot"))).error
            for _ in range(3):
                await session.page.evaluate("console.error('idle')")
                reset = await b.call(Request("reset"))
                assert not reset.error and PRIOR in reset.text and "reset_id" not in reset.text
                assert len(context.pages) == 1 and session.page.url == "about:blank"
                assert not host.stopped()
                assert len(context._impl_obj.listeners("page")) == 1
            result = (await b.call(act(MacroStep("goto", "/items/1")))).result
            assert result and result.ok and result.evidence and not any(result.evidence.values())
            assert await session.page.evaluate("document.cookie") == "session=ok"
            await session.page.evaluate("fetch('/401').then(r=>r.status)")
            interrupted = await b.call(Request("snapshot"))
            assert not interrupted.detach and "Sign-in verified" in interrupted.error
            assert context.pages == [session.page]
            assert (
                await Client(host.cfg, build_info(), host=_NO_START).call(Request("status"))
            ).text == "VALID"
            assert not (await b.call(Request("reset"))).error
            assert not host.stopped()
            login = await b.call(act(MacroStep("goto", "/login")))
            assert login.detach and login.result and login.result.auth_expired
            assert "login navigation during step 1" in str(login.result.error)
        finally:
            a.close()
            b.close()


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("status", [401, 500])
async def test_shared_idle_401_verifies_before_detach(status: int) -> None:
    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            assert (await client.call(act(MacroStep("goto", "/items/1")))).result

            async def verify(route: Route) -> None:
                await route.fulfill(status=status, body="synthetic")

            await session.context.route(session.host.cfg.app.base_url + "/", verify)
            await session.page.evaluate("fetch('/401').then(() => null)")
            reply = await client.call(Request("snapshot"))
            assert reply.detach == (status == 401)
            assert ("HTTP 401 during idle" if status == 401 else "inconclusive") in reply.error
            assert session.context.pages == [session.page]
        finally:
            client.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_login_keeps_draft_and_stops_on_verification_failure(
    host_page: tuple[owner.Owner, BrowserContext, list[Callable[..., Any]]],
) -> None:
    host, context, verifier = host_page
    original = context.pages[0]
    await original.goto(host.cfg.app.base_url + "/items/1")
    await original.locator("#note").fill("draft")
    messages: list[str] = []
    async with asyncio.timeout(6):
        async with context.expect_page() as opened:
            task = asyncio.create_task(host.verify(True, messages.append))
        login = await opened.value
        await login.wait_for_url(host.cfg.app.base_url + "/")
        popup = await context.new_page()
        await login.close()
        while len(messages) < 2:
            await asyncio.sleep(0.01)
        assert not task.done()
        await popup.close()
        assert await task == "VALID"
    assert context.pages == [original] and await original.locator("#note").input_value() == "draft"
    assert messages[0].startswith("Sign in personally") and "extra tabs" in messages[1]
    assert host.stopped()
    await host.swap(host.cfg)
    verifier[0] = AsyncMock(return_value="EXPIRED")
    assert await host.verify(False, messages.append) == "EXPIRED"
    assert host.stopped() == LOGIN
    with pytest.raises(ValueError, match="personal login"):
        await host.swap(host.cfg)
    with pytest.raises(ValueError, match="personal login"):
        await host.verify(False, messages.append)


@pytest.mark.asyncio(loop_scope="module")
async def test_failed_swap_requires_explicit_reset(
    host_page: tuple[owner.Owner, BrowserContext, list[Callable[..., Any]]],
) -> None:
    host, context, _ = host_page
    create = context.new_page

    async def two_pages() -> object:
        await create()
        return await create()

    with patch.object(context, "new_page", two_pages):
        with pytest.raises(ValueError, match="stopped"):
            await host.swap(host.cfg)
    assert host.stopped() == RESET
    await host.swap(host.cfg)
    assert not host.stopped() and len(context.pages) == 1


async def simulate_login(host: owner.Owner, context: BrowserContext) -> None:
    messages: list[str] = []
    async with asyncio.timeout(8):
        async with context.expect_page() as opened:
            login = asyncio.create_task(host.verify(True, messages.append))
        tab = await opened.value
        await tab.wait_for_url(host.cfg.app.base_url)
        await tab.wait_for_function("document.cookie.includes('trial=active')")
        # Chrome only lets scripts close script-opened tabs. Model the user's close, not a bypass.
        await tab.close()
        assert await login == "VALID"
    assert len(messages) == 2 and "extra tabs" in messages[-1]
    await host.swap(host.cfg)
    page = context.pages[0]
    await page.goto(host.cfg.app.base_url)
    assert await page.evaluate("document.cookie") == "trial=active"


@pytest.mark.asyncio(loop_scope="module")
async def test_provider_closes_after_personal_login_tab(
    host_page: tuple[owner.Owner, BrowserContext, list[Callable[..., Any]]],
) -> None:
    host, context, _ = host_page
    origin = host.cfg.app.base_url
    host.cfg = WorkspaceConfig(App(origin + "/redirect"), host.cfg.browser)
    assert await host.verify(False, print) == "EXPIRED"
    assert host.stopped() == LOGIN
    host.cfg = WorkspaceConfig(App(origin + "/owner-login"), host.cfg.browser)
    await simulate_login(host, context)
    assert not host.stopped()


@pytest.mark.asyncio(loop_scope="module")
async def test_abandoned_login_stays_blocked() -> None:
    async with attached_owner() as session:
        host, context = session.host, session.context
        caller = Client(host.cfg, build_info(), host=_NO_START)
        observer = Client(host.cfg, build_info(), host=_NO_START)
        try:
            async with asyncio.timeout(6):
                async with context.expect_page() as opened:
                    login = asyncio.create_task(caller.call(Request("login")))
                tab = await opened.value
                await tab.wait_for_url(host.cfg.app.base_url + "/")
                caller.close()
                with pytest.raises(ValueError, match="Never replay"):
                    await login
                await detached(host)
            assert tab.is_closed() and len(context.pages) == 1
            assert (await observer.call(Request("snapshot"))).error == LOGIN
            assert "personal login" in (await observer.call(Request("reset"))).error
            assert len(context._impl_obj.listeners("page")) == 1
        finally:
            caller.close()
            observer.close()


def _headless_playwright(
    captured: list[BrowserContext], *, assert_visible: bool = False
) -> Callable[[], Any]:
    from playwright.async_api import async_playwright

    class _Factory:
        async def start(self) -> Any:
            pw = await async_playwright().start()
            real_launch = pw.chromium.launch_persistent_context

            async def launch(path: Path, **options: Any) -> BrowserContext:
                if assert_visible:
                    assert options["headless"] is False and options["chromium_sandbox"] is True
                    assert options["channel"] == "chrome"
                ctx = await real_launch(path, headless=True, chromium_sandbox=True, channel="chrome")
                captured.append(ctx)
                return ctx

            chromium: Any = pw.chromium
            chromium.launch_persistent_context = launch
            return pw

    return _Factory


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("independent_close", [False, True])
async def test_in_process_chrome_identity_and_graceful_exit(independent_close: bool) -> None:
    """Exercise the private Playwright pipe in-process. Not evidence for the visible launch."""
    cfg = load_config()
    reg = Registry()
    captured: list[BrowserContext] = []
    chrome = owner.PlaywrightChrome(start_playwright=_headless_playwright(captured, assert_visible=True))
    host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, "build")), 0, chrome=chrome)
    with reg.gate(), host.resources:
        reg.publish(host.record)
        try:
            await host.start_page(True, print)
            assert captured and host.record.chrome and reg.read() == host.record
            assert Process.read(host.record.chrome.pid) == host.record.chrome
            assert not host.stop.is_set()
            if independent_close:
                await captured[0].close()
                await asyncio.wait_for(host.stop.wait(), 5)
        finally:
            await host.shutdown()
        assert not reg.record.exists()
    with auth.profile(cfg):
        pass


@pytest.mark.asyncio(loop_scope="module")
async def test_shared_shutdown_flushes_storage_burst() -> None:
    """PlaywrightChrome.close must drain DOMStorage and close tabs before CDP Browser.close."""
    async with serve() as url:
        SETTINGS.write_text(CONFIG.format(url))
        cfg = load_config()
        reg = Registry()
        captured: list[BrowserContext] = []
        chrome = owner.PlaywrightChrome(start_playwright=_headless_playwright(captured))
        host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, "build")), 0, chrome=chrome)
        with reg.gate(), host.resources:
            reg.publish(host.record)
            try:
                await host.start_page(True, print)
                saved = captured[0].pages[0]
                reply = await host._tool(act(MacroStep("goto", "/spaces")), cfg)
                assert reply.result and reply.result.ok
                await saved.evaluate("""() => {
                    for (let i = 0; i < 10000; i++) localStorage.space = String(i)
                    localStorage.space = 'Green'
                    localStorage.recent = 'latest'
                }""")
            finally:
                await host.shutdown()
            assert saved.is_closed()
            assert not reg.record.exists()
        with auth.profile(cfg) as path:
            async with auth.browser_page(cfg, path, True) as page:
                await page.goto(url + "/spaces", wait_until="domcontentloaded")
                assert await page.evaluate("[localStorage.space, localStorage.recent]") == ["Green", "latest"]


@pytest.mark.asyncio(loop_scope="module")
async def test_client_lost_before_driver_ready_does_not_launch() -> None:
    cfg = load_config()
    reg = Registry()
    driver = MagicMock(stop=AsyncMock())
    entered = asyncio.Event()
    host_ref: list[owner.Owner] = []

    async def ready() -> object:
        entered.set()
        await host_ref[0].stop.wait()
        return driver

    factory = MagicMock(start=ready)
    chrome = owner.PlaywrightChrome(
        start_playwright=lambda: factory, can_launch=lambda: not host_ref[0].stop.is_set()
    )
    host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, "build")), 0, chrome=chrome)
    host_ref.append(host)
    with reg.gate(), host.resources:
        reg.publish(host.record)
        task = asyncio.create_task(host.start_page(True, print))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises((ValueError, asyncio.CancelledError)):
            await asyncio.wait_for(task, 2)
        await host.shutdown()
        driver.chromium.launch_persistent_context.assert_not_called()
        assert not reg.record.exists() and not chrome.attempted


def _unexpected_start(*_: object) -> Any:
    raise AssertionError("unexpected launch")


_NO_START = shared.HostPort(start_owner=_unexpected_start)


@asynccontextmanager
async def attached_owner(extra_config: str = "") -> AsyncIterator[_HostSession]:
    async with serve() as url:
        SETTINGS.write_text(CONFIG.format(url) + extra_config)
        cfg = load_config()
        temporary = WorkspaceConfig(App(url), Browser(executable_path=system_browser()))
        async with auth.browser_page(temporary, "", True, driver=_shared_temp_driver()) as tab:
            reg = Registry()
            host = owner.Owner(
                reg,
                cfg,
                Hello(reg.project, Identity.current(cfg, build_info())),
                0,
                chrome=InProcessChrome(tab.context),
                env=owner.OwnerEnv(install_signals=lambda *_: None),
            )
            ready, starter = socket.socketpair()
            ready.setblocking(False)
            loop = asyncio.get_running_loop()

            async def run() -> None:
                with reg.gate(), reg.listen() as listener:
                    await host.start_page(True, print)
                    await host.run(listener, starter)

            with ready, starter, patch.dict(os.environ, DISPLAY=":98"):
                task = asyncio.create_task(run())
                try:
                    assert await asyncio.wait_for(loop.sock_recv(ready, 1), 3) == b"1"
                    yield _HostSession(host, tab.context)
                finally:
                    host.stop.set()
                    await asyncio.wait_for(task, 5)
            assert not reg.record.exists() and not reg.socket.exists()


async def detached(host: owner.Owner) -> None:
    async with asyncio.timeout(3):
        while host.attached is not None or not host.idle.is_set():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio(loop_scope="module")
async def test_shared_source_check_keeps_the_hint_until_verified_use() -> None:
    from contextlib import closing

    from dokimos.core.models import Locator
    from dokimos.store import db, navigation

    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            with closing(db.connect(owner.DATABASE)) as conn:
                page = navigation.ensure_page(conn, "/items/:id")
                navigation.learn_frame(conn, page, "#form >> iframe[name=details]")
                navigation.upsert_locator(conn, Locator(page, "details", test_id="deep"), source=True)
                visit = act(MacroStep("goto", "/items/1"), MacroStep("wait", "text:Details"))
                opened = (await client.call(visit)).result
                assert opened and opened.ok
                observed = (await client.call(act(MacroStep("check", "details", "text=Details")))).result
                assert observed and observed.ok and not observed.cache
                assert "details" in navigation.control_sources(conn, page)[0]
                action = act(MacroStep("wait", "details"), MacroStep("click", "details"))
                used = (await client.call(action)).result
                assert used and used.ok and used.cache == ((1, "stored", "details"), (2, "reused", "details"))
        finally:
            client.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_owner_roundtrip_and_exclusion() -> None:
    async with attached_owner() as session:
        host = session.host
        a = Client(host.cfg, build_info(), host=_NO_START)
        b = Client(host.cfg, build_info(), host=_NO_START)
        try:
            result = await a.call(act(MacroStep("goto", "/items/1"), MacroStep("fill", "css:#note", "draft")))
            assert result.result and result.result.ok
            snap = await a.call(Request.tool(Snapshot(max_lines=1)))
            cursor = snap.text.split("next=")[1].split()[0]
            assert (await b.call(Request("snapshot"))).error == BUSY
            page2 = (await a.call(Request.tool(Snapshot(cursor=cursor)))).text
            found_ref = re.search(r"(?m)^ *(e\d+)", page2)
            assert found_ref and page2.startswith("snapshot=s")
            old = snapshot_id_of(page2) + ":" + found_ref[1]
            live = await b.call(Request("status"))
            assert live.text == "VALID"
            stale = (await a.call(act(MacroStep("click", old)))).result
            assert stale and not stale.ok and "Stale" in str(stale.error)
            a.close()
            await detached(host)
            await session.page.evaluate("console.error('old message')")
            await session.page.evaluate("fetch('/400').then(r=>r.status)")
            first = (await b.call(act(MacroStep("eval", value="note.value")))).result
            assert first and first.ok and "draft" in first.eval_results[0]
            assert "console=1" in str(first.prior_activity) and "http=1" in str(first.prior_activity)
            assert first.evidence and not any(first.evidence.values()) and not first.errors_observed
            assert PRIOR not in (await b.call(Request("snapshot"))).text
            assert "release" in str(
                await value_error(Client(host.cfg, "other", host=_NO_START), Request("status"))
            )
            SETTINGS.write_text("broken")
            snap_text = (await b.call(Request("snapshot"))).text
            assert snap_text
            note_match = re.search(r"(?m)^ *(e\d+) textbox Note", snap_text)
            assert note_match
            sid = snapshot_id_of(snap_text)
            fill = Act([MacroStep("fill", note_match[1], "changed")], snapshot_id=sid)
            revoked = (await b.call(Request.tool(fill))).result
            assert revoked and not revoked.ok and "counted controls" in str(revoked.error)
            assert await session.page.locator("#note").input_value() == "draft"
            assert (await b.call(Request("reset"))).error == auth.SETUP
            assert not (await Client(None, host=_NO_START).call(Request("release"))).error
        finally:
            a.close()
            b.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_a_client_change_leaves_the_draft_alone() -> None:
    async with attached_owner() as session:
        a, b = (Client(session.host.cfg, build_info(), host=_NO_START) for _ in "ab")
        try:
            assert (await a.call(act(MacroStep("goto", "/items/1")))).result
            await session.page.evaluate("note.onblur = note.onchange = () => { document.title += 'saved'; }")
            title = await session.page.title()
            entered = await a.call(act(MacroStep("fill", "css:#note", "draft")))
            assert entered.result and entered.result.ok
            a.close()
            await detached(session.host)
            assert (await b.call(Request("snapshot"))).text
            assert await session.page.title() == title
            assert await session.page.evaluate("document.activeElement.id") == "note"
        finally:
            a.close()
            b.close()


async def value_error(client: Client, request: Request) -> ValueError:
    with pytest.raises(ValueError, match="Shared Browser settings or build changed") as exc:
        await client.call(request)
    return exc.value


@pytest.mark.asyncio(loop_scope="module")
async def test_disconnect_during_operation_and_reset() -> None:
    async with attached_owner() as session:
        host = session.host
        a = Client(host.cfg, build_info(), host=_NO_START)
        b = Client(host.cfg, build_info(), host=_NO_START)
        try:
            await a.call(Request("snapshot"))
            call = asyncio.create_task(a.call(act(MacroStep("wait", "text:Not here"))))
            async with asyncio.timeout(3):
                while host.idle.is_set():
                    await asyncio.sleep(0.01)
            assert (await Client(None, host=_NO_START).call(Request("release"))).error == BUSY
            assert (await b.call(Request("status"))).error == BUSY
            a.close()
            with pytest.raises(ValueError, match="Never replay"):
                await call
            await detached(host)
            assert (await b.call(Request("snapshot"))).error == RESET
            assert "Replaced" in (await b.call(Request("reset"))).text
            assert (await b.call(Request("snapshot"))).text
        finally:
            a.close()
            b.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_plugin_disconnect_during_shared_action() -> None:
    # Only the clients are subprocesses. A missing fixture executable forbids a real detached launch.
    async with attached_owner('executable_path="/missing/fixture-chrome"\n') as session:
        host = session.host
        async with connect(Path.cwd(), Path.home()) as client:
            await client.tool("browser_act", steps=[{"op": "goto", "target": "/items/1"}])
            async with session.page.expect_request("**/never"):
                client.send(
                    id=1,
                    method="tools/call",
                    params={
                        "name": "browser_act",
                        "arguments": {"steps": [{"op": "eval", "value": "fetch('/never')"}]},
                    },
                )
            assert not host.idle.is_set()
            began = time.monotonic()
        assert time.monotonic() - began < 2
        await detached(host)
        async with connect(Path.cwd(), Path.home()) as replacement:
            assert RESET in await replacement.tool("browser_snapshot", error=True)
            assert "Replaced" in await replacement.tool("browser_reset")
            assert session.page.url == "about:blank"


@pytest.mark.asyncio(loop_scope="module")
async def test_control_lease_and_mcp_usage() -> None:
    async with attached_owner() as session:
        host, context = session.host, session.context
        server = mcp_server.Server(owner.DATABASE)
        notices: list[str] = []
        port = shared.HostPort(start_owner=_unexpected_start, on_notice=notices.append)
        client = Client(host.cfg, build_info(), host=port)
        before = session.page
        try:
            await before.evaluate("console.error('not current')")
            snap = await server.call(Snapshot())
            text = snap["content"][0]["text"]
            body, usage = text.rsplit("\n", 1)
            assert PRIOR in body and usage.startswith(f"usage bytes={len(body.encode())} ")
            async with asyncio.timeout(6):
                async with context.expect_page() as opened:
                    login = asyncio.create_task(client.call(Request("login")))
                tab = await opened.value
                await tab.wait_for_url(host.cfg.app.base_url + "/")
                for req in (Snapshot(), Act([MacroStep("goto", "/")]), Reset()):
                    reply = await server.call(req)
                    assert reply["isError"] and "BUSY" in str(reply)
                assert host.attached is not None and before == session.page
                await tab.close()
                assert (await login).text == "VALID"
                assert notices == [
                    "Shared Browser. The current page stays open.",
                    "Sign in personally in the new tab, then close that tab when ready. Do not close Chrome.",
                ]
            assert not (await server.call(Reset()))["isError"]
            result = await server.call(Act([MacroStep("goto", "/items/1")]))
            data = msgspec.json.decode(result["content"][0]["text"])
            size = data.pop("usage")[0]
            assert size == len(msgspec.json.encode(data)) and "prior_activity" not in data
            await server.browser.close()
            await detached(host)
            await session.page.evaluate("console.error('background')")
            first = await server.call(Act([MacroStep("eval", value="1")]))
            data = msgspec.json.decode(first["content"][0]["text"])
            assert "console=1" in data["prior_activity"]
            size = data.pop("usage")[0]
            assert size == len(msgspec.json.encode(data))
        finally:
            await server.browser.close()
            client.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_shared_invalid_act_rejected_before_dialing_owner() -> None:
    from dokimos.browser.connection import Browser as BrowserSession

    transport = MagicMock(lost=False, call=AsyncMock())
    cfg = load_config()
    session = BrowserSession(
        owner.DATABASE,
        load_cfg=lambda: cfg,
        make_shared=lambda _c, _b: transport,
    )
    try:
        outcome = await session.execute(Act([MacroStep("goto", "   ")]))
        assert outcome.result and not outcome.result.ok and "goto" in str(outcome.result.error)
        transport.call.assert_not_awaited()
    finally:
        await session.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_shutdown_requires_observed_exit_and_absent_marker() -> None:
    cfg = load_config()
    for observed, leftover in ((True, False), (True, True), (False, False)):

        class FakeChrome:
            def __init__(self, exited: bool) -> None:
                self._exited = exited
                self._attempted = False
                self.closed = False
                self.profile: Path | None = None

            @property
            def attempted(self) -> bool:
                return self._attempted

            async def launch(
                self,
                cfg: WorkspaceConfig,
                profile: Path,
                *,
                on_pinned: Callable[[Process], None],
                on_stop: Callable[[], None],
            ) -> BrowserContext:
                self._attempted = True
                self.profile = profile
                if self._exited:
                    on_pinned(Process.read(os.getpid()))
                page = MagicMock(url="about:blank")
                ctx = MagicMock(pages=[page])
                page.context = ctx
                return ctx

            async def close(self, *, on_unresolved: Callable[[], None]) -> bool:
                self.closed = True
                return self._exited

        reg = Registry()
        fake = FakeChrome(observed)
        host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, "build")), 0, chrome=fake)
        with reg.gate(), host.resources:
            reg.publish(host.record)
            await host.start_page(True, print)
            assert fake.profile is not None
            marker = fake.profile / "SingletonLock"
            with simulated_lock(fake.profile, "test-only") if leftover else nullcontext():
                if observed and not leftover:
                    await host.shutdown()
                    assert not reg.record.exists()
                else:
                    with pytest.raises(ValueError, match="unresolved"):
                        await host.shutdown()
                    retained = msgspec.json.decode(reg.record.read_bytes(), type=Record)
                    assert retained.chrome_exit_observed == observed
                    assert marker.is_symlink() == leftover
                    reg.forget()
                assert fake.closed


async def command(*args: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *plugin_command(Path.cwd())[:-1],
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), 30)
    assert proc.returncode is not None and not err
    return proc.returncode, out.decode()


def pin_owner(reg: Registry) -> int:
    record = reg.read()
    pid = record.owner.pid
    handle = os.pidfd_open(pid)
    try:
        proc = Path(f"/proc/{pid}")
        assert proc.stat().st_uid == os.getuid() and (proc / "cwd").resolve() == Path.cwd()
        assert b"--shared-owner" in (proc / "cmdline").read_bytes().split(b"\0")
        assert Process.read(pid).start == record.owner.start
        return handle
    except BaseException:
        os.close(handle)
        raise


async def request_shutdown(handle: int) -> None:
    signal.pidfd_send_signal(handle, signal.SIGTERM)
    ready, _, _ = await asyncio.to_thread(select.select, [handle], [], [], 20)
    assert ready, "Test owner did not finish normal shutdown"


async def release_fixture(reg: Registry, handle: int | None) -> None:
    if not reg.record.exists() and not reg.socket.exists():
        return
    try:
        code, message = await command("browser", "release")
        assert not code and "closed" in message
    except BaseException:
        if handle is not None and not select.select([handle], [], [], 0)[0]:
            await request_shutdown(handle)
        raise


@pytest.mark.asyncio(loop_scope="module")
async def test_failed_fixture_release_is_not_a_pass() -> None:
    reg = Registry()
    with (
        registered(reg, load_config()),
        patch(f"{__name__}.command", AsyncMock(return_value=(1, BUSY))),
        patch(f"{__name__}.request_shutdown", AsyncMock()) as stop,
        patch.object(select, "select", return_value=([], [], [])),
    ):
        with pytest.raises(AssertionError):
            await release_fixture(reg, None)
        stop.assert_not_called()
        with pytest.raises(AssertionError):
            await release_fixture(reg, 42)
        stop.assert_awaited_once_with(42)


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.skipif(
    os.getenv("GITHUB_ACTIONS") != "true",
    reason="Visible detached Chrome requires a disposable hosted runner",
)
async def test_visible_shared_browser_on_hosted_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    assert os.environ["DOKIMOS_VISIBLE_TESTS"] == "1"
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
    assert os.environ["DISPLAY"] and Path(os.environ["XAUTHORITY"]).is_file()
    monkeypatch.setenv("FAKE_CLIENT_SECRET", "fixture")
    home, project = Path.home(), Path.cwd()
    reg = Registry()
    handle = None
    async with serve() as origin:
        SETTINGS.write_text(CONFIG.format(origin + "/owner-login"))
        cfg = load_config()
        auth.require_native(cfg)
        try:

            class _CapturingChrome(owner.PlaywrightChrome):
                def __init__(self) -> None:
                    super().__init__()
                    self.context: BrowserContext | None = None

                async def launch(
                    self,
                    cfg: WorkspaceConfig,
                    profile: Path,
                    *,
                    on_pinned: Callable[[Process], None],
                    on_stop: Callable[[], None],
                ) -> BrowserContext:
                    self.context = await super().launch(cfg, profile, on_pinned=on_pinned, on_stop=on_stop)
                    return self.context

            captured_chrome = _CapturingChrome()
            host = owner.Owner(
                reg, cfg, Hello(reg.project, Identity.current(cfg, build_info())), 0, chrome=captured_chrome
            )
            with reg.gate(), host.resources:
                reg.publish(host.record)
                try:
                    await host.start_page(True, print)
                    assert captured_chrome.context is not None
                    await simulate_login(host, captured_chrome.context)
                finally:
                    await host.shutdown()
            reg = Registry()
            async with connect(project, home) as a:
                await a.tool("browser_reset")
                handle = pin_owner(reg)
                initial = reg.read()
                assert initial.owner.parent != a.proc.pid
                assert initial.chrome and Process.read(initial.chrome.pid) == initial.chrome
                chrome = Path(f"/proc/{initial.chrome.pid}")
                args = (chrome / "cmdline").read_bytes()
                assert all(
                    x not in args for x in (b"--headless", b"--no-sandbox", b"--remote-debugging-port")
                )
                assert b"FAKE_CLIENT_SECRET=" not in (chrome / "environ").read_bytes()
                assert b"FAKE_CLIENT_SECRET=" not in Path(f"/proc/{initial.owner.pid}/environ").read_bytes()
                setup = [
                    {"op": "goto", "target": "/items/1"},
                    {"op": "fill", "target": "css:#note", "value": "draft"},
                    {
                        "op": "eval",
                        "value": "document.cookie='trial=active; path=/';window.trialToken='original'",
                    },
                ]
                await a.tool("browser_act", steps=setup)
                snap = await a.tool("browser_snapshot")
                ref = re.search(r"(?m)^ *(e\d+) textbox Note", snap)
                assert ref
                sid = snapshot_id_of(snap)
                waited = await a.tool(
                    "browser_act", steps=[{"op": "wait", "target": ref[1]}], snapshot_id=sid
                )
                assert '"ok":true' in waited
                partial = await a.tool("browser_snapshot", max_lines=1)
                cursor = partial.split("next=")[1].split()[0]
                async with connect(project, home) as b:
                    assert "BUSY" in await b.tool("browser_snapshot", error=True)
                began = time.monotonic()
            assert time.monotonic() - began < 2
            assert reg.read() == initial
            async with connect(project, home) as b:
                assert "cursor" in await b.tool("browser_snapshot", cursor=cursor, error=True)
                stale = [{"op": "wait", "target": ref[1]}]
                assert "Stale" in await b.tool("browser_act", steps=stale, snapshot_id=sid, error=True)
                read = [{"op": "eval", "value": "[trialToken,note.value,document.cookie]"}]
                values = await b.tool("browser_act", steps=read)
                assert all(word in values for word in ("original", "draft", "trial=active"))
                assert (await command("auth", "status", "--live"))[0] == 0
                assert "draft" in await b.tool("browser_act", steps=read)
                await b.tool("browser_reset", reload_auth=False)
                assert reg.read() == initial and Process.read(initial.chrome.pid) == initial.chrome
            SETTINGS.write_text("[invalid")
            code, message = await command("browser", "release")
            assert code == 0 and "closed" in message
            assert not reg.record.exists() and not reg.socket.exists()
            with auth.profile(cfg):
                pass
            SETTINGS.write_text(CONFIG.format(origin + "/owner-login"))
            os.close(handle)
            handle = None
            async with connect(project, home) as a:
                await a.tool("browser_reset")
                restarted = reg.read()
                assert restarted.owner.parent != a.proc.pid and restarted.chrome != initial.chrome
                handle = pin_owner(reg)
                await request_shutdown(handle)
            assert not reg.record.exists() and not reg.socket.exists()
            with auth.profile(cfg):
                pass
        finally:
            try:
                await release_fixture(reg, handle)
            finally:
                if handle is not None:
                    os.close(handle)


@pytest.mark.asyncio(loop_scope="module")
async def test_shared_batch(capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            assert record(start()) == 0
            token = issue(capsys)
            rejected = await client.call(Request.tool(Act([MacroStep("wait", "e1")], run_id=token)))
            assert rejected.result and "snapshot_id" in str(rejected.result.error)
            await client.call(
                Request.tool(Act([MacroStep("goto", "/items/1")], run_id=token, screenshot=True))
            )
            session.page.set_default_timeout(750)
            check = MacroStep("check", "text:Open", "visible")
            bad = MacroStep("check", "text:Open", "unpressed")
            rejected = await client.call(act(check, bad))
            assert rejected.result and rejected.result.steps_completed == 0
            assert "Step 2" in str(rejected.result.error) and not rejected.result.screenshot_path
            assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 0
            failed = await client.call(
                Request.tool(
                    Act([MacroStep("wait", "testid:v1"), check], run_id=capsys.readouterr().out.strip())
                )
            )
            assert failed.result and "timed out" in str(failed.result.error)
            token = issue(capsys, attempt=3)
            corrected = await client.call(Request.tool(Act([check], run_id=token, screenshot=True)))
            assert corrected.result and corrected.result.ok
            for disabled in (False, True):
                await session.page.get_by_text("Open").evaluate("(el,flag)=>el.disabled=flag", disabled)
                assert record(dict(kind="batch", case="C0", attempt=3, revision="abc", record="item1")) == 0
                repeated = await client.call(
                    Request.tool(Act([check], run_id=capsys.readouterr().out.strip()))
                )
                assert repeated.result and repeated.result.ok
                assert bool(repeated.result.screenshot_path) is disabled
            await session.page.get_by_text("Open").evaluate("el=>el.disabled=false")
            token = issue(capsys, attempt=4)
            opened = await client.call(Request.tool(Act([MacroStep("click", "text:Open")], run_id=token)))
            assert opened.result and opened.result.ok and await session.page.locator("dialog").is_visible()
            assert main(argv=["report", "trial"]) == 0
            text = capsys.readouterr().out
            assert ".dokimos/runs/trial/step-" in text and "graphql_checked" in text
            assert "preflight" not in text and "wait_timeout" in text and "Uncertain action" not in text
        finally:
            client.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_shared_recovered_transition(capsys: pytest.CaptureFixture[str]) -> None:
    from report_helpers import recovered_transition

    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            await recovered_transition(lambda cmd: client.call(Request.tool(cmd)), capsys)
            assert await session.page.evaluate("window.visits") == 1
        finally:
            client.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_shared_visit_and_independent_proof(capsys: pytest.CaptureFixture[str]) -> None:
    from contextlib import closing

    from dokimos.store import db
    from report_helpers import record
    from test_intermittent import events
    from test_invoices import INVOICE, RULES, dispatch, invoice
    from test_verified import DETAIL, TOP, issue, mapped, scope, steps

    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            first = await client.call(act(MacroStep("goto", "/items/1")))
            assert first.result and first.result.ok
            await session.page.set_content(TOP)
            with closing(db.connect(owner.DATABASE)) as conn:
                mapped(conn, "#content")
            origin = session.host.cfg.app.base_url.rstrip("/")

            async def detail(route: Route) -> None:
                await route.fulfill(content_type="text/html", body='<b id="record">1073</b>' + INVOICE)

            await session.page.route("**/detail", detail)

            async def serve_invoice(route: Route) -> None:
                await route.fulfill(
                    content_type="text/html", body=TOP + '<iframe id="content" src="/detail"></iframe>'
                )

            await session.page.route("**/items/1073", serve_invoice)
            assert record(scope(), "arrival") == 0
            key = issue("arrival", capsys, 1, 1073, frame="#content", live=dict(DETAIL, frame_origin=origin))
            arrival = await client.call(Request.tool(Act(steps(1073), key, True)))
            assert arrival.result and arrival.result.ok, arrival
            tree = (await client.call(Request.tool(Snapshot()))).text
            data = invoice(tree, "shared", RULES, origin=origin)
            token, checks = dispatch(data, "shared", capsys)
            request = Request.tool(Act(checks, token, True, snapshot_id=snapshot_id_of(tree)))
            proof = await client.call(request)
            assert proof.result and proof.result.ok and proof.result.unattempted == (), proof
            assert (await client.call(request)).error
            assert len(events("shared", "observation")) == 3
        finally:
            client.close()


@pytest.mark.asyncio(loop_scope="module")
async def test_shared_api_status(capsys: pytest.CaptureFixture[str]) -> None:
    from report_helpers import api_click

    async with attached_owner() as session:
        client = Client(session.host.cfg, build_info(), host=_NO_START)
        try:
            text = await api_click(lambda cmd: client.call(Request.tool(cmd)), capsys, "send()")
            assert "## C0 PASS" in text and "API PATCH /orders/:id 200 · observed 200" in text
        finally:
            client.close()
