"""Synthetic browser profiles are confined to a temporary home."""

import stat
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from playwright.async_api import BrowserType, Error

from dokimos.browser import auth, locators
from dokimos.core.config import App, Browser, WorkspaceConfig

APP = App("https://app.example.test", auth_hosts=("login.example.test",))
CFG = WorkspaceConfig(APP)


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("HOME", str(tmp_path))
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


def test_login_route_detection() -> None:
    assert auth._eligible("https://app.example.test/dashboard", APP)
    assert auth._eligible("https://app.example.test/?next=/login", APP)
    assert auth._eligible("https://app.example.test/dashboard#/login", APP)
    assert auth._eligible("https://app.example.test/settings/sign-in-methods", APP)
    assert auth._eligible("https://app.example.test/login-page", APP)
    assert not auth._eligible("https://app.example.test/login", APP)
    assert not auth._eligible("https://app.example.test/logout/confirm", APP)
    assert not auth._eligible("https://app.example.test/sign_in", APP)


def test_profile_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with auth.profile(CFG, True) as path:
        assert path.parent == auth.private_dir() / "profiles" and len(path.name) == 64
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
    (auth.private_dir() / "profiles").symlink_to(tmp_path)
    with pytest.raises(PermissionError), auth.profile(CFG, True):
        pytest.fail("symlink accepted")
    monkeypatch.setenv("HOME", str(Path.cwd()))
    with pytest.raises(ValueError, match="outside"), auth.profile(CFG, True):
        pytest.fail("profile in application")


def test_offline_cli() -> None:
    old = Path(".dokimos/auth/state.enc")
    old.parent.mkdir()
    key = auth.private_dir() / "master.key"
    old.write_bytes(b"old file")
    key.write_bytes(b"old key")

    def check(expected: str) -> None:
        start = time.perf_counter()
        cmd = Path(sys.executable).with_name("dokimos")
        result = subprocess.run([cmd, "auth", "status"], capture_output=True, text=True, timeout=2)  # noqa: S603
        assert time.perf_counter() - start < 0.1
        assert result.returncode == 1 and result.stdout.startswith(expected) and not result.stderr
        assert old.read_bytes() == b"old file" and key.read_bytes() == b"old key"

    check("MISSING")
    assert not (auth.private_dir() / "profiles").exists()
    with auth.profile(CFG, True) as path:
        check("BUSY. Dokimos profile is in use")
        with patch.object(BrowserType, "launch_persistent_context") as launch:
            assert auth.control("login", CFG, live=False) == 1
            assert auth.control("status", CFG, live=True) == 1
            launch.assert_not_called()
    check("UNCHECKED")
    lock = path / "SingletonLock"
    lock.symlink_to("external")
    try:
        check("LOCK_PRESENT")
        assert lock.is_symlink()
        assert lock.readlink() == Path("external")
    finally:
        lock.unlink()


@pytest.mark.parametrize("target", ["foreign-12345", "malformed", None])
def test_unverified_lock(target: str | None, capsys: pytest.CaptureFixture[str]) -> None:
    with auth.profile(CFG, True) as path:
        lock = path / "SingletonLock"
    if target is None:
        lock.write_text("private")
    else:
        lock.symlink_to(target)
    try:
        with patch.object(BrowserType, "launch_persistent_context") as launch:
            for action in ("status", "login"):
                assert auth.control(action, CFG, live=True) == 1
                message = capsys.readouterr().out
                assert message.startswith("LOCK_PRESENT. Owner unknown.")
                assert "/dokimos:setup" in message
                assert str(path) not in message and (target or "private") not in message
            launch.assert_not_called()
        if target is None:
            assert lock.read_text() == "private"
        else:
            assert str(lock.readlink()) == target
    finally:
        lock.unlink()


def test_status_rejects_unsafe_profile(capsys: pytest.CaptureFixture[str]) -> None:
    with auth.profile(CFG, True) as path:
        path.chmod(0o755)
    assert auth.control("status", CFG, live=True) == 1
    assert capsys.readouterr().out.startswith("Unsafe ownership")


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
    with patch("asyncio.sleep", AsyncMock(side_effect=lambda _: ctx.pages.pop(0))):
        assert await auth.initial_page(ctx, True) is second
    first.goto.assert_not_called()
    ctx.new_page.assert_not_called()
    ctx.pages = []
    await auth.initial_page(ctx, False)
    ctx.new_page.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_and_launch_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    with auth.profile(CFG, True) as path:
        monkeypatch.setattr(auth, "LOGIN_TIMEOUT", 0)
        with pytest.raises(TimeoutError):
            await auth.check_session(CFG, path, login=True)
        for reason in ("SingletonLock", "Opening in existing browser session", "browser unavailable"):
            with patch.object(BrowserType, "launch_persistent_context", AsyncMock(side_effect=Error(reason))):
                expected = "BUSY. Browser" if reason != "browser unavailable" else "unavailable"
                with pytest.raises(ValueError, match=expected):
                    await auth.check_session(CFG, path)
    with auth.profile(CFG) as again:
        assert again == path


def test_private_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = auth.private_dir()
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    link = tmp_path / "linked-home"
    link.symlink_to(tmp_path)
    monkeypatch.setenv("HOME", str(link))
    with pytest.raises(ValueError, match="linked-home"):
        auth.private_dir()
    shared = tmp_path / "shared"
    home = shared / "home"
    home.mkdir(parents=True)
    shared.chmod(0o777)
    monkeypatch.setenv("HOME", str(home))
    with pytest.raises(ValueError, match="shared"):
        auth.private_dir()
    monkeypatch.setenv("HOME", str(tmp_path))
    (root / "counted.allow").symlink_to(tmp_path / "unrelated")
    with pytest.raises(ValueError, match="0600"):
        locators.require_approval(("button",), "sample")
    (root / "counted.allow").unlink()
    allow = root / "counted.allow"
    allow.write_text("a" * 64 + "\n")
    allow.chmod(0o600)
    hard = tmp_path / "hard-allow"
    hard.hardlink_to(allow)
    with pytest.raises(ValueError, match="0600"):
        locators.require_approval(("button",), "sample")
    hard.unlink()
    allow.write_text(("a" * 64 + "\n") * 1100)
    with pytest.raises(ValueError, match="0600"):
        locators.require_approval(("button",), "sample")
