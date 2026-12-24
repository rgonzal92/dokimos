"""Synthetic browser profiles are confined to a temporary home."""

import os
import socket
import stat
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import BrowserContext, Error

from diagnostics import check_offline_status
from dokimos.browser import auth
from dokimos.core.config import App, Browser, WorkspaceConfig
from dokimos.core.files import personal_storage, require_approval, safe_file
from dokimos.core.models import Locator
from profile_lock import simulated_lock

APP = App("https://app.example.test", auth_hosts=("login.example.test",))
CFG = WorkspaceConfig(APP)


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").write_text('[app]\nbase_url = "https://app.example.test"')


def test_application_origins() -> None:
    assert APP.allowed("https://app.example.test:443/page")
    assert not APP.allowed("https://app.example.test:9000/")
    assert not APP.allowed("https://app.example.test.evil.test/")
    assert not APP.allowed("https://app.example.test\\@other.example.test/")
    assert not APP.allowed("https://app.example.test:invalid/")
    assert not APP.allowed("http://app.example.test/")
    assert not APP.allowed("https://login.example.test/")
    # Each unsafe character is refused on its own, and the first printable one is not.
    assert not APP.allowed("https://app.example.test\\page")
    assert not APP.allowed("https://app.example.test/a b")
    assert not APP.allowed("https://app.example.test/\x00")
    assert APP.allowed("https://app.example.test/!")
    assert not APP.allowed("https://user@app.example.test/")
    extra = App("https://app.example.test", allowed_hosts=("cdn.example.test",))
    assert extra.allowed("https://cdn.example.test/a.js")
    assert not extra.allowed("ftp://cdn.example.test/a.js")


@pytest.mark.parametrize(("scheme", "port"), [("https", 443), ("http", 80)])
def test_host_rules_recognize_omitted_default_ports(scheme: str, port: int) -> None:
    app = App("https://app.example.test", (f"cdn.invalid:{port}",), (f"login.invalid:{port}",))
    for suffix in ("", f":{port}"):
        sign_in = f"{scheme}://login.invalid{suffix}"
        assert app.signing_in(sign_in) and app.sign_in_url(sign_in) and not app.allowed(sign_in)
        assert app.allowed(f"{scheme}://cdn.invalid{suffix}")
        assert app.sign_in_url(f"{scheme}://cdn.invalid{suffix}/login")
    assert not app.signing_in(f"{scheme}://login.invalid:8443")
    assert not app.allowed(f"{scheme}://cdn.invalid:8443")
    with pytest.raises(ValueError, match="auth_hosts"):
        App(f"{scheme}://app.invalid", auth_hosts=(f"app.invalid:{port}",))


def test_invalid_sign_in_addresses_are_ignored() -> None:
    for url in (
        "https://[invalid",
        "https://login.example.test:invalid",
        "https://login.example.test:65536",
        "https://login.example.test:0",
        "https://login.example.test:",
        "https://user@login.example.test/",
        "https://login.example.test/\n",
        "https://app.example.test:invalid/login",
    ):
        assert not APP.signing_in(url)
        assert not APP.sign_in_url(url)
        assert not APP.allowed(url)


@pytest.mark.asyncio
async def test_login_route_detection() -> None:
    async def check(final_url: str) -> str:
        page: Any = MagicMock(url=final_url)
        page.goto = AsyncMock(return_value=MagicMock(ok=True, request=MagicMock(redirected_from=None)))
        return await auth.verify_page(page, APP)

    for valid in (
        "https://app.example.test/dashboard",
        "https://app.example.test/?next=/login",
        "https://app.example.test/dashboard#/login",
        "https://app.example.test/settings/sign-in-methods",
        "https://app.example.test/login-page",
    ):
        assert await check(valid) == "VALID"
    for expired in (
        "https://app.example.test/login",
        "https://app.example.test/LOGIN",
        "https://app.example.test/logout/confirm",
        "https://app.example.test/sign_in",
    ):
        assert await check(expired) == "EXPIRED"


def test_idle_expiry_records_first_navigation_without_page_data() -> None:
    from dokimos.browser.monitors import Monitor

    page = MagicMock()
    page.context.pages = [page]
    monitor = Monitor(page, APP, testing=True, clock=lambda: 42)
    listeners = [callback for (event, callback), _ in page.on.call_args_list if event == "framenavigated"]
    unrelated = MagicMock(url="https://login.example.test/")
    for navigate in listeners:
        navigate(unrelated)
    assert not monitor.expired and not monitor.stopped
    page.main_frame.url = "https://login.example.test/?private"
    for navigate in listeners:
        navigate(page.main_frame)
    first = "login navigation during idle, no action started at 1970-01-01 00:00:42 UTC"
    assert monitor.expire("later") == first
    monitor.close()


@pytest.mark.asyncio
async def test_idle_and_in_batch_callbacks_share_no_details() -> None:
    from dokimos.browser.monitors import Monitor

    page = MagicMock()
    monitor = Monitor(page, APP, testing=True)
    listeners = {event: callback for (event, callback), _ in page.on.call_args_list}
    dialog = MagicMock(spec=["type", "dismiss"], type="alert", dismiss=AsyncMock())

    async def events() -> None:
        listeners["download"](None)
        listeners["console"](MagicMock(type="error", text="SYNTHETIC_CONSOLE"))
        listeners["pageerror"](MagicMock(message="SYNTHETIC_EXCEPTION"))
        await listeners["dialog"](dialog)

    await events()
    await events()
    _, (details, counts, _) = await monitor.run(events)
    assert dialog.dismiss.await_count == 3
    assert details == tuple(
        f"<untrusted_evidence>\n{text}\n</untrusted_evidence>"
        for text in ("console.error", "pageerror", "dialog alert")
    )
    for kind in ("download", "console", "page", "dialog"):
        assert counts["unassigned_" + kind] == 2 and counts[kind] == 1
    monitor.close()


def test_profile_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with auth.profile(CFG, True) as path:
        assert path.parent == personal_storage(create=True) / "profiles" and len(path.name) == 64
        assert stat.S_IMODE(path.stat().st_mode) == stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        with pytest.raises(ValueError, match="BUSY"), auth.profile(CFG):
            pytest.fail("a second owner entered")
        for cfg in [
            WorkspaceConfig(App("https://other.test")),
            WorkspaceConfig(APP, Browser(channel="msedge")),
            WorkspaceConfig(APP, Browser(executable_path="/bin/custom")),
        ]:
            with auth.profile(cfg, True) as other:
                assert other != path
        second = tmp_path / "other"
        second.mkdir()
        monkeypatch.chdir(second)
        with auth.profile(CFG, True) as other:
            assert other != path
    monkeypatch.chdir(tmp_path / "project")
    with auth.profile(CFG) as again:
        assert again == path
    path.chmod(0o755)
    with pytest.raises(PermissionError), auth.profile(CFG):
        pytest.fail("unsafe mode accepted")


def test_profile_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (personal_storage(create=True) / "profiles").symlink_to(tmp_path)
    with pytest.raises(PermissionError), auth.profile(CFG, True):
        pytest.fail("symlink accepted")
    monkeypatch.setenv("HOME", str(Path.cwd()))
    with pytest.raises(ValueError, match="outside"), auth.profile(CFG, True):
        pytest.fail("profile in application")


def _fail_if_opened() -> tuple[list[Path | str], auth.BrowserDriver]:
    opened: list[Path | str] = []

    @asynccontextmanager
    async def open_context(
        _cfg: WorkspaceConfig, path: Path | str, _headless: bool
    ) -> AsyncIterator[BrowserContext]:
        opened.append(path)
        raise AssertionError("browser launch should not be attempted")
        yield MagicMock()

    return opened, auth.BrowserDriver(open_context=open_context)


def test_offline_cli() -> None:
    old = Path(".dokimos/auth/state.enc")
    old.parent.mkdir()
    key = personal_storage(create=True) / "master.key"
    old.write_bytes(b"old file")
    key.write_bytes(b"old key")

    def check(expected: str) -> None:
        check_offline_status("default", expected)
        assert old.read_bytes() == b"old file" and key.read_bytes() == b"old key"

    check("MISSING")
    assert not (personal_storage(create=True) / "profiles").exists()
    opened, driver = _fail_if_opened()
    with auth.profile(CFG, True) as path:
        check("BUSY. Dokimos profile is in use. If this session's Info-only Check shows profile=owned")
        ours, _, other = auth.offline_status(CFG).partition(", this session holds it. ")
        assert ours and other == "Otherwise ask its owner to release it."
        assert not auth.control("login", CFG, live=False, driver=driver).ok
        assert not auth.control("status", CFG, live=True, driver=driver).ok
        assert not opened
    check("UNCHECKED")
    with simulated_lock(path, "external") as lock:
        check("LOCK_PRESENT")
        assert lock.is_symlink()
        assert lock.readlink() == Path("external")


@pytest.mark.parametrize("target", ["external", None])
def test_simulated_lock_cleanup(tmp_path: Path, target: str | None) -> None:
    marker = tmp_path / "SingletonLock"
    with pytest.raises(AssertionError, match="deliberate failure"), simulated_lock(tmp_path, target):
        assert marker.exists(follow_symlinks=False)
        raise AssertionError("deliberate failure")
    assert not marker.exists(follow_symlinks=False)

    with simulated_lock(tmp_path, target):
        before = marker.lstat()
        with pytest.raises(FileExistsError), simulated_lock(tmp_path, None):
            pytest.fail("overwrote a pre-existing lock")
        assert marker.lstat() == before
    assert not marker.exists(follow_symlinks=False)


@pytest.mark.parametrize("target", ["external", None])
def test_simulated_lock_preserves_replacement(tmp_path: Path, target: str | None) -> None:
    with TemporaryDirectory(dir=tmp_path) as folder:
        with simulated_lock(Path(folder), target) as marker:
            marker.unlink()
            if target is None:
                marker.write_text("external")
            else:
                marker.symlink_to(target)
        if target is None:
            assert marker.read_text() == "external"
        else:
            assert marker.readlink() == Path(target)


def test_stale_lock_is_left_for_chrome() -> None:
    with subprocess.Popen([sys.executable, "-c", ""]) as gone:
        pass
    with auth.profile(CFG, True) as path:
        pass
    with simulated_lock(path, f"{socket.gethostname()}-{gone.pid}") as lock:
        assert auth.offline_status(CFG).startswith("UNCHECKED. A closed browser left a stale lock.")
        with auth.profile(CFG) as again:
            assert again == path and lock.is_symlink()
        shared = WorkspaceConfig(APP, browser=Browser(shared=True, headless=False))
        with auth.profile(shared, True) as strict:
            pass
        with simulated_lock(strict, str(lock.readlink())):
            assert auth.offline_status(shared).startswith("LOCK_PRESENT. Owner unknown.")


@pytest.mark.parametrize("pid", [os.getpid(), 1])
def test_any_running_process_keeps_the_lock(pid: int) -> None:
    with auth.profile(CFG, True) as path:
        pass
    with simulated_lock(path, f"{socket.gethostname()}-{pid}"):
        opened, driver = _fail_if_opened()
        for action in ("status", "login"):
            result = auth.control(action, CFG, live=True, driver=driver)
            assert result.text.startswith("LOCK_PRESENT. A process with the lock's number is running")
            assert str(path) not in result.text and socket.gethostname() not in result.text
        assert not opened


@pytest.mark.parametrize(
    "target", ["foreign-12345", "malformed", f"{socket.gethostname()}-0", f"{socket.gethostname()}-x", None]
)
def test_unverified_lock(target: str | None) -> None:
    with auth.profile(CFG, True) as path:
        pass
    with simulated_lock(path, target) as lock:
        opened, driver = _fail_if_opened()
        for action in ("status", "login"):
            result = auth.control(action, CFG, live=True, driver=driver)
            assert not result.ok
            assert result.text.startswith("LOCK_PRESENT. Owner unknown.")
            assert "/dokimos:setup" in result.text
            assert str(path) not in result.text and (target or "private") not in result.text
        assert not opened
        if target is None:
            assert lock.read_text() == "private"
        else:
            assert str(lock.readlink()) == target


def test_status_rejects_unsafe_profile() -> None:
    with auth.profile(CFG, True) as path:
        path.chmod(0o755)
    result = auth.control("status", CFG, live=True)
    assert not result.ok and result.text.startswith("Unsafe ownership")


@pytest.mark.asyncio
async def test_restored_tabs_and_recovery() -> None:
    first, second = MagicMock(url="https://restored.test"), MagicMock(url="about:blank")
    ctx = MagicMock(pages=[first, second], new_page=AsyncMock())
    with pytest.raises(ValueError, match="restored"):
        await auth.initial_page(ctx, False)
    ctx.pages = [first]
    with pytest.raises(ValueError, match="restored"):
        await auth.initial_page(ctx, False)
    ctx.pages.append(second)
    notices: list[str] = []

    async def pop_first(_: float) -> None:
        ctx.pages.pop(0)

    assert await auth.initial_page(ctx, True, notices.append, sleep=pop_first) is second
    assert notices and "restored" in notices[0]
    first.goto.assert_not_called()
    ctx.new_page.assert_not_called()
    ctx.pages = []
    await auth.initial_page(ctx, False)
    ctx.new_page.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_and_launch_failure() -> None:
    with auth.profile(CFG, True) as path:
        with pytest.raises(TimeoutError):
            await auth.check_session(CFG, path, login=True, driver=auth.BrowserDriver(timeout=0))
        for reason in ("SingletonLock", "Opening in existing browser session", "browser unavailable"):

            @asynccontextmanager
            async def failing(
                _cfg: WorkspaceConfig, _path: Path | str, _headless: bool, msg: str = reason
            ) -> AsyncIterator[BrowserContext]:
                raise Error(msg)
                yield MagicMock()

            expected = "BUSY. Browser" if reason != "browser unavailable" else "unavailable"
            with pytest.raises(ValueError, match=expected):
                await auth.check_session(CFG, path, driver=auth.BrowserDriver(open_context=failing))
    with auth.profile(CFG) as again:
        assert again == path


def test_private_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = personal_storage(create=True)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    link = tmp_path / "linked-home"
    link.symlink_to(tmp_path)
    shared = tmp_path / "shared"
    home = shared / "home"
    home.mkdir(parents=True)
    shared.chmod(0o777)
    with monkeypatch.context() as unsafe:
        unsafe.setenv("HOME", str(link))
        with pytest.raises(ValueError, match="linked-home"):
            personal_storage(create=True)
        unsafe.setenv("HOME", str(home))
        with pytest.raises(ValueError, match="shared"):
            personal_storage(create=True)
        for bad_home in ("relative-home", str(tmp_path / "a" / ".." / "home")):
            unsafe.setenv("HOME", bad_home)
            with pytest.raises(ValueError, match="outside the application"):
                personal_storage()
        unsafe.setenv("HOME", str(tmp_path))
        unsafe.chdir(tmp_path)
        with pytest.raises(ValueError, match="outside the application"):
            personal_storage()
    (root / "counted.allow").symlink_to(tmp_path / "unrelated")
    with pytest.raises(ValueError, match="0600"):
        require_approval(("button",), "sample")
    (root / "counted.allow").unlink()
    allow = root / "counted.allow"
    allow.write_text("a" * 64 + "\n")
    allow.chmod(0o600)
    hard = tmp_path / "hard-allow"
    hard.hardlink_to(allow)
    with pytest.raises(ValueError, match="0600"):
        require_approval(("button",), "sample")
    hard.unlink()
    allow.write_text(("a" * 64 + "\n") * 1100)
    with pytest.raises(ValueError, match="0600"):
        require_approval(("button",), "sample")


def test_a_private_file_of_another_user_is_refused() -> None:
    def info(uid: int) -> os.stat_result:
        return os.stat_result((stat.S_IFREG | 0o600, 1, 1, 1, uid, 0, 10, 0, 0, 0))

    assert safe_file(info(os.getuid())) and not safe_file(info(os.getuid() + 1))


def test_counted_approval_covers_one_control_in_one_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = Locator(0, "new", test_id="tab")
    text = f'["{Path.cwd()}",[["https","app.example.test"],"/counts",' + (
        '{"page_id":0,"intent":"new","frame_chain":"","test_id":"tab",'
        '"aria_role":null,"aria_name":null,"stable_selector":null}]]'
    )
    key = sha256(text.encode()).hexdigest()
    identity = (("https", "app.example.test"), "/counts", saved)
    with pytest.raises(ValueError, match=f"Personal approval required for sample: {key}"):
        require_approval(identity, "sample")
    allow = personal_storage() / "counted.allow"
    allow.write_text(key)
    allow.chmod(0o600)
    require_approval(identity, "sample")
    with pytest.raises(ValueError, match="Personal approval required"):
        require_approval((identity[0], "/else", saved), "sample")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="Personal approval required"):
        require_approval(identity, "sample")


@pytest.mark.parametrize("extra", ["gate.invalid", "GATE.invalid:8443"])
def test_overlapping_hosts(extra: str) -> None:
    with pytest.raises(ValueError, match="auth_hosts"):
        App("https://nettle.invalid", (extra,), ("gate.invalid",))
    with pytest.raises(ValueError, match="auth_hosts"):
        App("https://nettle.invalid", auth_hosts=("nettle.invalid:443",))


@pytest.mark.asyncio
async def test_origin_and_http_status() -> None:
    config = App("https://fern.invalid", allowed_hosts=("gate.invalid",))
    page: Any = MagicMock(url="https://gate.invalid/oauth2/authorize")
    response = MagicMock(ok=True, request=MagicMock(redirected_from=None))
    page.goto = AsyncMock(return_value=response)
    assert await auth.verify_page(page, config) != "VALID"
    page.url = config.base_url
    response.ok, response.status = False, 404
    with pytest.raises(ValueError, match="HTTP 404"):
        await auth.verify_page(page, config)


def test_connection_question() -> None:
    question = auth.connection_question(
        lambda path: "Linux Microsoft WSL2" if path == "/proc/version" else "root=/dev/ice"
    )
    assert "Shared Browser" not in question and "default" in question


@pytest.mark.parametrize(
    ("verify", "landing", "expected", "launches"),
    [
        (True, "/", "EXPIRED", [False, True]),
        (False, "/", "UNCHECKED", [False]),
        (False, "/login", "Finish sign-in", [False]),
    ],
)
def test_login_verifies_saved_sign_in_unless_deferred_to_mcp(
    verify: bool, landing: str, expected: str, launches: list[bool]
) -> None:
    opened: list[bool] = []

    @asynccontextmanager
    async def launch(
        _cfg: WorkspaceConfig, _path: Path | str, headless: bool
    ) -> AsyncIterator[BrowserContext]:
        opened.append(headless)
        page = MagicMock(url="about:blank")
        context = MagicMock(pages=[page])
        page.context = context

        async def navigate(*_args: object, **_kwargs: object) -> MagicMock:
            page.url = APP.base_url + ("/login" if headless else landing)
            if not headless:
                context.pages.clear()
            return MagicMock(ok=True)

        page.goto = navigate
        page.is_closed.return_value = not headless
        page.close = AsyncMock()
        context.new_page = AsyncMock()
        yield context

    driver = auth.BrowserDriver(open_context=launch, sleep=AsyncMock())
    result = auth.control("login", CFG, verify=verify, driver=driver)
    assert opened == launches and result.text.startswith(expected)
    assert result.ok == (expected == "UNCHECKED")
