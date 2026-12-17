"""Shared browser policy and protocol. No detached Chrome on developer machines."""

import asyncio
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
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import msgspec
import pytest
import pytest_asyncio
from playwright.async_api import BrowserContext

from dokimos.browser import auth
from dokimos.browser.shared import Client, Request, require_native
from dokimos.browser.shared import _owner as owner
from dokimos.browser.shared import _protocol as shared
from dokimos.browser.shared import _registry as registry
from dokimos.browser.shared._owner import LOGIN, PRIOR, RESET
from dokimos.browser.shared._protocol import Hello
from dokimos.browser.shared._registry import BUSY, Identity, Process, Record, Registry
from dokimos.core.config import App, Browser, WorkspaceConfig, load_config
from dokimos.core.models import Act, MacroStep, Reset, Snapshot
from dokimos.surface import build_info, mcp_server
from mcp_client import connect, plugin_command
from synthetic_app import serve, system_browser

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
        cmd = Path(sys.executable).with_name("dokimos")
        start = time.monotonic()
        result = subprocess.run([cmd, "auth", "status"], capture_output=True, timeout=2)  # noqa: S603
        assert time.monotonic() - start < 0.1
        assert result.returncode == 1 and result.stdout.startswith(expected.encode()) and not result.stderr
        assert not Registry().lock.exists()

    check("MISSING")
    probe = (
        "import sys; from dokimos.surface.cli import main; "
        "sys.argv=['dokimos', 'auth', 'status']; assert main() == 1; "
        "assert not {'asyncio', 'playwright', 'dokimos.browser.shared'} & sys.modules.keys()"
    )
    subprocess.run([sys.executable, "-IB", "-c", probe], check=True, capture_output=True)  # noqa: S603
    assert not (auth.private_dir() / "profiles").exists()
    with auth.profile(cfg, True) as path:
        check("BUSY")
        with auth.profile(normal, True) as other:
            assert path != other
    check("UNCHECKED")
    marker = path / "SingletonLock"
    marker.symlink_to("inert-test-marker")
    try:
        check("LOCK_PRESENT")
        with auth.profile(normal) as other:
            assert other != path and marker.is_symlink()
    finally:
        marker.unlink()


@pytest.mark.asyncio
async def test_unsupported_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPLAY", ":98")
    monkeypatch.setenv("WSL_INTEROP", "synthetic")
    cfg = load_config()
    with (
        patch.object(shared, "_start") as start,
        patch.object(asyncio, "open_unix_connection") as attach,
    ):
        for request in (Request("login"), Request("status"), Request("snapshot")):
            with pytest.raises(ValueError, match=registry.WSL):
                await Client(cfg).call(request)
        server = mcp_server.Server(owner.DATABASE)
        reply = await server.call(Reset())
        assert reply["isError"] and registry.WSL in str(reply)
        assert not (auth.private_dir() / "profiles").exists() and not Registry().lock.exists()
        monkeypatch.delenv("WSL_INTEROP")
        with patch.object(Path, "read_text", return_value="no root information"):
            with pytest.raises(ValueError, match=registry.UNAVAILABLE):
                await Client(cfg).call(Request("login"))
        with patch.object(Path, "read_text", return_value="Linux Microsoft WSL2 root=UUID=test"):
            with pytest.raises(ValueError, match=registry.WSL):
                await Client(cfg).call(Request("login"))
        start.assert_not_called()
        attach.assert_not_called()
    with patch.object(Path, "read_text", return_value="root=UUID=test"):
        require_native(cfg)
        with pytest.raises(ValueError, match="headless=false"):
            require_native(WorkspaceConfig(cfg.app, Browser(shared=True)))
        monkeypatch.delenv("DISPLAY")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        with pytest.raises(ValueError, match="display"):
            require_native(cfg)


@pytest.mark.asyncio
async def test_uncertain_start_and_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPLAY", ":98")
    cfg = load_config()
    reg = Registry()
    release = Request("release")
    with patch.object(shared, "_start") as start:
        assert "No registered" in (await Client(None).call(release)).text
        with reg.gate(), pytest.raises(ValueError, match="BUSY"):
            await Client(None).call(release)
        with pytest.raises(ValueError, match="MISSING"):
            await Client(cfg).call(Request("status"))
        with auth.profile(cfg, True) as path:
            with pytest.raises(ValueError, match="BUSY"):
                await Client(cfg).call(Request("status"))
        marker = path / "SingletonLock"
        marker.symlink_to("fixture")
        try:
            with pytest.raises(ValueError, match="LOCK_PRESENT"):
                await Client(cfg).call(Request("status"))
            assert marker.readlink() == Path("fixture")
        finally:
            marker.unlink()
        record = Record(Identity.current(cfg, "build"), Process.read(os.getpid()))
        for observed in (True, False):
            reg.publish(msgspec.structs.replace(record, chrome_exit_observed=observed))
            before = reg.record.read_bytes()
            for client, req in ((Client(cfg), Request("login")), (Client(None), release)):
                with pytest.raises(ValueError, match="LOCK_PRESENT"):
                    await client.call(req)
            assert reg.record.read_bytes() == before
            reg.forget()
            reg = Registry()
        with socket.socket(socket.AF_UNIX) as sock, reg.address() as address:
            sock.bind(address)
            with pytest.raises(ValueError, match="LOCK_PRESENT"):
                await Client(None).call(release)
            assert reg.socket.exists()
        reg.socket.unlink()
        start.assert_not_called()


@pytest.mark.asyncio
async def test_racing_starts_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPLAY", ":98")
    cfg = load_config()
    claimed = asyncio.Event()

    async def stall(lock: int, hello: Hello, _root: Path) -> None:
        assert lock >= 0 and hello.challenge
        claimed.set()
        await asyncio.Event().wait()

    with (
        patch.object(shared, "STARTUP", 0.25),
        patch.object(shared, "_start", AsyncMock(side_effect=stall)) as start,
    ):
        first = asyncio.create_task(Client(cfg).call(Request("login")))
        await asyncio.wait_for(claimed.wait(), 1)
        with pytest.raises(ValueError, match="BUSY"):
            await Client(cfg).call(Request("login"))
        with pytest.raises(ValueError, match="Never replay"):
            await first
        assert start.await_count == 1
    reg = Registry()
    with reg.gate() as fd:
        assert fd is not None and not (reg.root / "profiles").exists()


@pytest.mark.asyncio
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
            assert not host.live and not chrome.attempted


def test_shared_config_and_doctor(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface import cli

    monkeypatch.setenv("WSL_INTEROP", "fixture")
    assert cli.main(argv=["doctor"]) == 1
    assert registry.WSL in capsys.readouterr().out and not Registry().lock.exists()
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
    with pytest.raises(OSError), reg.gate():
        pytest.fail("linked lock accepted")
    assert load_config().browser.shared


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
    for bad in (Hello("wrong", ident), Hello(reg.project, ident, protocol=20), Hello(reg.project, None)):
        with pytest.raises(ValueError):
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
        with patch.object(os, "getuid", return_value=os.getuid() + 1):
            with pytest.raises(ValueError, match="LOCK_PRESENT"):
                registry.peer(second)


@pytest.mark.asyncio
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
        profile_info: os.stat_result,
        *,
        stop: asyncio.Event,
        on_pinned: Callable[[Process], None],
        on_exit: Callable[[], None],
        on_disconnect: Callable[[], None],
    ) -> BrowserContext:
        self._attempted = True
        return self._context

    async def close(self, *, on_unresolved: Callable[[], None]) -> bool:
        return True


@pytest_asyncio.fixture
async def host_page() -> AsyncIterator[owner.Owner]:
    # Use an ordinary, in-process temporary browser to exercise Owner page logic, not a detached launch.
    async with serve() as url:
        SETTINGS.write_text(CONFIG.format(url))
        cfg = load_config()
        temporary = WorkspaceConfig(App(url), Browser(executable_path=system_browser()))
        async with auth.browser_page(temporary, "", True) as tab:
            reg = Registry()
            host = owner.Owner(
                reg,
                cfg,
                Hello(reg.project, Identity.current(cfg, build_info())),
                0,
                chrome=InProcessChrome(tab.context),
            )
            with host.resources:
                await host.start_page(True, print)
                try:
                    yield host
                finally:
                    if host.live:
                        await host.live.close()


def act(*steps: MacroStep) -> Request:
    return Request.tool(Act(list(steps)))


@pytest.mark.asyncio
async def test_swap_stops_and_prior_activity() -> None:
    async with attached_owner() as host:
        assert host.live is not None
        a = Client(host.cfg, build_info())
        b = Client(host.cfg, build_info())
        try:
            await a.call(act(MacroStep("goto", "/items/1")))
            await host.live.page.evaluate("console.error('synthetic')")
            await host.live.page.evaluate("document.cookie='session=ok; path=/'")
            async with host.live.page.expect_request("**/never"):
                await host.live.page.evaluate("void fetch('/never')")
            a.close()
            await detached(host)
            snapshot = await b.call(Request("snapshot"))
            assert PRIOR in snapshot.text and "console=1" in snapshot.text
            assert "synthetic" not in snapshot.text and "incomplete_requests=1" in snapshot.text
            context = host.live.page.context
            await context.new_page()
            assert "Popup" in (await b.call(Request("snapshot"))).error
            for _ in range(3):
                assert not (await b.call(Request("reset"))).error
                assert host.live is not None
                assert context.pages == [host.live.page] and host.live.page.url == "about:blank"
                assert not host.live.stopped
                assert len(context._impl_obj.listeners("page")) == 1
            result = (await b.call(act(MacroStep("goto", "/items/1")))).result
            assert result and result.ok and result.evidence and not any(result.evidence.values())
            assert await host.live.page.evaluate("document.cookie") == "session=ok"
            await host.live.page.evaluate("fetch('/401').then(r=>r.status)")
            assert (await b.call(Request("snapshot"))).detach
            assert "unverified" in (await b.call(Request("reset"))).error
            assert (await Client(host.cfg, build_info()).call(Request("status"))).text == "VALID"
            assert not (await b.call(Request("reset"))).error
            assert not host.stopped()
        finally:
            a.close()
            b.close()


@pytest.mark.asyncio
async def test_login_keeps_draft_and_stops_on_verification_failure(host_page: owner.Owner) -> None:
    assert host_page.live is not None
    original = host_page.live.page
    context = original.context
    await original.goto(host_page.cfg.app.base_url + "/items/1")
    await original.locator("#note").fill("draft")
    messages: list[str] = []
    async with asyncio.timeout(6):
        async with context.expect_page() as opened:
            task = asyncio.create_task(host_page.verify(True, messages.append))
        login = await opened.value
        await login.wait_for_url(host_page.cfg.app.base_url + "/")
        popup = await context.new_page()
        await login.close()
        while len(messages) < 2:
            await asyncio.sleep(0.01)
        assert not task.done()
        await popup.close()
        assert await task == "VALID"
    assert original == host_page.live.page and await original.locator("#note").input_value() == "draft"
    assert messages[0].startswith("Sign in personally") and "extra tabs" in messages[1]
    assert host_page.stopped()
    await host_page.swap(host_page.cfg)
    with patch.object(auth, "verify_page", AsyncMock(return_value="EXPIRED")):
        assert await host_page.verify(False, messages.append) == "EXPIRED"
    assert host_page.stopped() == LOGIN
    with pytest.raises(ValueError, match="personal login"):
        await host_page.swap(host_page.cfg)
    with pytest.raises(ValueError, match="personal login"):
        await host_page.verify(False, messages.append)


@pytest.mark.asyncio
async def test_failed_swap_requires_explicit_reset(host_page: owner.Owner) -> None:
    assert host_page.live is not None
    context = host_page.live.page.context
    create = context.new_page

    async def two_pages() -> object:
        await create()
        return await create()

    with patch.object(context, "new_page", two_pages):
        with pytest.raises(ValueError, match="stopped"):
            await host_page.swap(host_page.cfg)
    assert host_page.stopped() == RESET
    await host_page.swap(host_page.cfg)
    assert not host_page.stopped() and len(context.pages) == 1


async def simulate_login(host: owner.Owner) -> None:
    assert host.live is not None
    context = host.live.page.context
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
    assert host.live is not None
    await host.live.page.goto(host.cfg.app.base_url)
    assert await host.live.page.evaluate("document.cookie") == "trial=active"


@pytest.mark.asyncio
async def test_provider_closes_after_personal_login_tab(host_page: owner.Owner) -> None:
    origin = host_page.cfg.app.base_url
    host_page.cfg = WorkspaceConfig(App(origin + "/redirect"), host_page.cfg.browser)
    assert await host_page.verify(False, print) == "EXPIRED"
    assert host_page.stopped() == LOGIN
    host_page.cfg = WorkspaceConfig(App(origin + "/owner-login"), host_page.cfg.browser)
    await simulate_login(host_page)
    assert not host_page.stopped()


@pytest.mark.asyncio
async def test_abandoned_login_stays_blocked() -> None:
    async with attached_owner() as host:
        assert host.live is not None
        context = host.live.page.context
        caller = Client(host.cfg, build_info())
        observer = Client(host.cfg, build_info())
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
            assert tab.is_closed() and context.pages == [host.live.page]
            assert (await observer.call(Request("snapshot"))).error == LOGIN
            assert "personal login" in (await observer.call(Request("reset"))).error
            assert len(context._impl_obj.listeners("page")) == 1
        finally:
            caller.close()
            observer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("independent_close", [False, True])
async def test_in_process_chrome_identity_and_graceful_exit(
    monkeypatch: pytest.MonkeyPatch, independent_close: bool
) -> None:
    """Exercise the private Playwright pipe in-process. Not evidence for the visible launch."""
    from playwright.async_api import BrowserType

    cfg = load_config()
    reg = Registry()
    chrome = owner.PlaywrightChrome()
    host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, "build")), 0, chrome=chrome)
    launch = BrowserType.launch_persistent_context

    async def headless(browser: BrowserType, path: Path, **options: object) -> object:
        assert options["headless"] is False and options["chromium_sandbox"] is True
        assert options["channel"] == "chrome"
        return await launch(browser, path, headless=True, chromium_sandbox=True, channel="chrome")

    monkeypatch.setattr(BrowserType, "launch_persistent_context", headless)
    with reg.gate(), host.resources:
        reg.publish(host.record)
        try:
            await host.start_page(True, print)
            assert host.live and host.record.chrome and reg.read() == host.record
            assert Process.read(host.record.chrome.pid) == host.record.chrome
            assert not host.stop.is_set()
            if independent_close:
                await host.live.page.context.close()
                await asyncio.wait_for(host.stop.wait(), 5)
        finally:
            await host.shutdown()
        assert not reg.record.exists()
    with auth.profile(cfg):
        pass


@pytest.mark.asyncio
async def test_shared_shutdown_flushes_storage_burst(monkeypatch: pytest.MonkeyPatch) -> None:
    """PlaywrightChrome.close must drain DOMStorage and close tabs before CDP Browser.close."""
    from playwright.async_api import BrowserType

    async with serve() as url:
        SETTINGS.write_text(CONFIG.format(url))
        cfg = load_config()
        reg = Registry()
        chrome = owner.PlaywrightChrome()
        host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, "build")), 0, chrome=chrome)
        launch = BrowserType.launch_persistent_context

        async def headless(browser: BrowserType, path: Path, **options: object) -> object:
            return await launch(browser, path, headless=True, chromium_sandbox=True, channel="chrome")

        monkeypatch.setattr(BrowserType, "launch_persistent_context", headless)
        with reg.gate(), host.resources:
            reg.publish(host.record)
            try:
                await host.start_page(True, print)
                assert host.live is not None
                saved = host.live.page
                assert (await host.live.act(Act([MacroStep("goto", "/spaces")]))).ok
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


@pytest.mark.asyncio
async def test_client_lost_before_driver_ready_does_not_launch() -> None:
    cfg = load_config()
    reg = Registry()
    chrome = owner.PlaywrightChrome()
    host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, "build")), 0, chrome=chrome)
    driver = MagicMock(stop=AsyncMock())
    entered = asyncio.Event()

    async def ready() -> object:
        entered.set()
        await host.stop.wait()
        return driver

    with reg.gate(), host.resources, patch.object(owner, "async_playwright") as factory:
        reg.publish(host.record)
        factory.return_value.start = ready
        task = asyncio.create_task(host.start_page(True, print))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises((ValueError, asyncio.CancelledError)):
            await asyncio.wait_for(task, 2)
        await host.shutdown()
        driver.chromium.launch_persistent_context.assert_not_called()
        assert not reg.record.exists() and not chrome.attempted


@asynccontextmanager
async def attached_owner(extra_config: str = "") -> AsyncIterator[owner.Owner]:
    async with serve() as url:
        SETTINGS.write_text(CONFIG.format(url) + extra_config)
        cfg = load_config()
        temporary = WorkspaceConfig(App(url), Browser(executable_path=system_browser()))
        async with auth.browser_page(temporary, "", True) as tab:
            reg = Registry()
            host = owner.Owner(
                reg,
                cfg,
                Hello(reg.project, Identity.current(cfg, build_info())),
                0,
                chrome=InProcessChrome(tab.context),
            )
            ready, starter = socket.socketpair()
            ready.setblocking(False)
            loop = asyncio.get_running_loop()

            async def run() -> None:
                with reg.gate(), reg.listen() as listener:
                    await host.start_page(True, print)
                    with patch.object(loop, "add_signal_handler"):
                        await host.run(listener, starter)

            with (
                ready,
                starter,
                patch.dict(os.environ, DISPLAY=":98"),
                patch.object(shared, "_start", side_effect=AssertionError("unexpected launch")),
            ):
                task = asyncio.create_task(run())
                try:
                    assert await asyncio.wait_for(loop.sock_recv(ready, 1), 3) == b"1"
                    yield host
                finally:
                    host.stop.set()
                    await asyncio.wait_for(task, 5)
            assert not reg.record.exists() and not reg.socket.exists()


async def detached(host: owner.Owner) -> None:
    async with asyncio.timeout(3):
        while host.attached is not None or not host.idle.is_set():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_owner_roundtrip_and_exclusion() -> None:
    async with attached_owner() as host:
        assert host.live is not None
        a = Client(host.cfg, build_info())
        b = Client(host.cfg, build_info())
        try:
            result = await a.call(act(MacroStep("goto", "/items/1"), MacroStep("fill", "css:#note", "draft")))
            assert result.result and result.result.ok
            snap = await a.call(Request.tool(Snapshot(max_lines=1)))
            cursor = snap.text.split("next=")[1].split()[0]
            assert (await b.call(Request("snapshot"))).error == BUSY
            page2 = (await a.call(Request.tool(Snapshot(cursor=cursor)))).text
            found_ref = re.search(r"(s\d+:e\d+)", page2)
            assert found_ref
            old = found_ref[1]
            live = await b.call(Request("status"))
            assert live.text == "VALID"
            stale = (await a.call(act(MacroStep("click", old)))).result
            assert stale and not stale.ok and "Stale" in str(stale.error)
            a.close()
            await detached(host)
            await host.live.page.evaluate("console.error('old message')")
            await host.live.page.evaluate("fetch('/400').then(r=>r.status)")
            first = (await b.call(act(MacroStep("eval", value="note.value")))).result
            assert first and first.ok and "draft" in first.eval_results[0]
            assert "console=1" in str(first.prior_activity) and "http=1" in str(first.prior_activity)
            assert first.evidence and not any(first.evidence.values()) and not first.errors_observed
            assert PRIOR not in (await b.call(Request("snapshot"))).text
            assert "release" in str(await value_error(Client(host.cfg, "other"), Request("status")))
            SETTINGS.write_text("broken")
            snap_text = (await b.call(Request("snapshot"))).text
            assert snap_text
            note_match = re.search(r"(s\d+:e\d+) textbox Note", snap_text)
            assert note_match
            revoked = (await b.call(act(MacroStep("fill", note_match[1], "changed")))).result
            assert revoked and not revoked.ok and "counted controls" in str(revoked.error)
            assert await host.live.page.locator("#note").input_value() == "draft"
            assert (await b.call(Request("reset"))).error == auth.SETUP
            assert not (await Client(None).call(Request("release"))).error
        finally:
            a.close()
            b.close()


async def value_error(client: Client, request: Request) -> ValueError:
    with pytest.raises(ValueError) as exc:
        await client.call(request)
    return exc.value


@pytest.mark.asyncio
async def test_disconnect_during_operation_and_reset() -> None:
    async with attached_owner() as host:
        a = Client(host.cfg, build_info())
        b = Client(host.cfg, build_info())
        try:
            await a.call(Request("snapshot"))
            call = asyncio.create_task(a.call(act(MacroStep("wait", "text:Not here"))))
            async with asyncio.timeout(3):
                while host.idle.is_set():
                    await asyncio.sleep(0.01)
            assert (await Client(None).call(Request("release"))).error == BUSY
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


@pytest.mark.asyncio
async def test_plugin_disconnect_during_shared_action() -> None:
    # Only the clients are subprocesses. A missing fixture executable forbids a real detached launch.
    async with attached_owner('executable_path="/missing/fixture-chrome"\n') as host:
        assert host.live is not None
        async with connect(Path.cwd(), Path.home()) as client:
            await client.tool("browser_act", steps=[{"op": "goto", "target": "/items/1"}])
            async with host.live.page.expect_request("**/never"):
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
            assert host.live and host.live.page.url == "about:blank"


@pytest.mark.asyncio
async def test_control_lease_and_mcp_usage() -> None:
    async with attached_owner() as host:
        assert host.live is not None
        server = mcp_server.Server(owner.DATABASE)
        client = Client(host.cfg, build_info())
        before = host.live.page
        context = before.context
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
                assert host.attached is not None and before == host.live.page
                await tab.close()
                assert (await login).text == "VALID"
            assert not (await server.call(Reset()))["isError"]
            result = await server.call(Act([MacroStep("goto", "/items/1")]))
            data = msgspec.json.decode(result["content"][0]["text"])
            size = data.pop("usage")[0]
            assert size == len(msgspec.json.encode(data)) and "prior_activity" not in data
            await server.browser.close()
            await detached(host)
            assert host.live is not None
            await host.live.page.evaluate("console.error('background')")
            first = await server.call(Act([MacroStep("eval", value="1")]))
            data = msgspec.json.decode(first["content"][0]["text"])
            assert "console=1" in data["prior_activity"]
            size = data.pop("usage")[0]
            assert size == len(msgspec.json.encode(data))
        finally:
            await server.browser.close()
            client.close()


@pytest.mark.asyncio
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
                launch_cfg: WorkspaceConfig,
                profile: Path,
                profile_info: os.stat_result,
                *,
                stop: asyncio.Event,
                on_pinned: Callable[[Process], None],
                on_exit: Callable[[], None],
                on_disconnect: Callable[[], None],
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
            if leftover:
                marker.symlink_to("test-only")
            try:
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
            finally:
                if leftover:
                    marker.unlink()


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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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
        require_native(cfg)
        try:
            host = owner.Owner(reg, cfg, Hello(reg.project, Identity.current(cfg, build_info())), 0)
            with reg.gate(), host.resources:
                reg.publish(host.record)
                try:
                    await host.start_page(True, print)
                    assert host.live
                    await simulate_login(host)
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
                ref = re.search(r"(s\d+:e\d+) textbox Note", snap)
                assert ref
                await a.tool("browser_act", steps=[{"op": "wait", "target": ref[1]}])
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
                assert "Stale" in await b.tool("browser_act", steps=stale, error=True)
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
