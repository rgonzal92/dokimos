"""TEST-005. Only synthetic storage in a temporary home directory."""

import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import InvalidToken
from playwright.async_api import Page, StorageState

from dokimos.browser import auth
from dokimos.core.config import App, WorkspaceConfig

APP = App("https://app.example.test", auth_hosts=("login.example.test",))
SESSION: StorageState = {"cookies": [{"name": "demo", "value": "private-sample", "expires": -1}]}


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").write_text('[app]\nbase_url = "https://app.example.test"')


def test_private_round_trip_and_damage() -> None:
    assert auth.load_storage_state() is None
    auth.save_storage_state(SESSION)
    key = Path.home() / ".local/share/dokimos/master.key"
    for path in (auth.STATE, key):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert b"private-sample" not in path.read_bytes()
        path.chmod(0o644)
        with pytest.raises(PermissionError):
            auth.load_storage_state()
        path.chmod(0o600)
    assert auth.load_storage_state() == SESSION
    auth.STATE.write_bytes(b"invalid")
    with pytest.raises(InvalidToken):
        auth.load_storage_state()


def test_unsafe_auth_directory(tmp_path: Path) -> None:
    auth.STATE.parent.symlink_to(tmp_path)
    with pytest.raises(PermissionError):
        auth.save_storage_state(SESSION)
    assert not (tmp_path / "state.enc").exists()


def test_failed_login_preserves_state(monkeypatch: pytest.MonkeyPatch) -> None:
    auth.save_storage_state(SESSION)
    with pytest.raises(ValueError):
        auth.save_storage_state({})
    monkeypatch.setattr(os, "replace", MagicMock(side_effect=OSError))
    with pytest.raises(OSError):
        auth.save_storage_state({"cookies": [{"expires": time.time() + 99}]})
    assert list(auth.STATE.parent.iterdir()) == [auth.STATE]
    assert auth.load_storage_state() == SESSION


def test_expiry() -> None:
    assert auth.auth_status(None) == "MISSING"
    assert auth.auth_status({"cookies": [{"expires": 1}]}) == "EXPIRED"
    assert auth.auth_status(SESSION) == "VALID"
    assert auth.auth_status({"cookies": [{"expires": time.time() + 30}]}) == "VALID"
    stored: StorageState = {
        "origins": [{"origin": APP.base_url, "localStorage": [{"name": "a", "value": "b"}]}]
    }
    assert auth.auth_status(stored) == "VALID"


def test_application_origins() -> None:
    assert APP.allowed("https://app.example.test:443/page")
    assert not APP.allowed("https://app.example.test:9000/")
    assert not APP.allowed("https://app.example.test.evil.test/")
    assert not APP.allowed("https://app.example.test\\@other.example.test/")
    assert not APP.allowed("https://app.example.test:invalid/")
    assert not APP.allowed("http://app.example.test/")
    assert not APP.allowed("https://login.example.test/")


def test_offline_cli() -> None:
    for expected in ("MISSING", "VALID", "EXPIRED"):
        if expected == "VALID":
            auth.save_storage_state(SESSION)
        if expected == "EXPIRED":
            auth.STATE.write_bytes(auth._cipher(create=False).encrypt(b'{"cookies":[{"expires":1}]}'))
        start = time.perf_counter()
        cmd = Path(sys.executable).with_name("dokimos")
        result = subprocess.run([cmd, "auth", "status"], capture_output=True, text=True, timeout=2)  # noqa: S603
        assert time.perf_counter() - start < 0.1
        assert result.returncode == (expected != "VALID")
        assert result.stdout.strip() == expected
        assert not result.stderr


@pytest.mark.asyncio
async def test_window_close_and_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    page = MagicMock(spec=Page)
    page.url = APP.base_url
    page.is_closed.side_effect = [False, True]
    page.context.cookies = AsyncMock(return_value=SESSION["cookies"])
    page.context.storage_state = AsyncMock(return_value={})
    assert await auth.login_interactive(page, APP) == SESSION
    page.context.storage_state.assert_awaited_once_with(indexed_db=True)
    page.url = "https://login.example.test"
    page.is_closed.side_effect = [True]
    with pytest.raises(ValueError):
        await auth.login_interactive(page, APP)
    monkeypatch.setattr(auth, "LOGIN_TIMEOUT", 0)
    page.is_closed.side_effect = [False]
    with pytest.raises(TimeoutError):
        await auth.login_interactive(page, APP)


@pytest.mark.asyncio
async def test_latest_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    page = MagicMock(spec=Page)
    page.url = APP.base_url
    page.is_closed.side_effect = [False, False, True]
    page.context.cookies = AsyncMock(side_effect=[SESSION["cookies"], []])
    page.context.storage_state = AsyncMock(return_value={})
    with pytest.raises(ValueError):
        await auth.login_interactive(page, APP)
    page.is_closed.side_effect = [False, True]
    page.context.cookies = AsyncMock(return_value=SESSION["cookies"])
    stored = {"origins": [{"origin": APP.base_url, "localStorage": [{"name": "a", "value": "b"}]}]}
    page.context.storage_state = AsyncMock(return_value=stored)
    assert await auth.login_interactive(page, APP) == stored
    page.url = APP.base_url + "/logout"
    page.is_closed.side_effect = [False, True]
    with pytest.raises(ValueError):
        await auth.login_interactive(page, APP)


@pytest.mark.asyncio
@pytest.mark.parametrize("valid", [True, False])
async def test_verified_save(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], valid: bool
) -> None:
    from unittest.mock import patch

    auth.save_storage_state(SESSION)
    old = auth.STATE.read_bytes()
    browser = MagicMock(close=AsyncMock())
    page = MagicMock(spec=Page)
    page.url = APP.base_url if valid else "https://login.example.test"

    async def verify(*args: object, **kwargs: object) -> MagicMock:
        browser.close.assert_awaited_once()
        assert auth.STATE.read_bytes() == old
        return MagicMock(ok=True, request=MagicMock(redirected_from=None))

    page.goto = AsyncMock(side_effect=verify)
    context = MagicMock(new_page=AsyncMock(return_value=page))
    with (
        patch.object(auth, "launch", AsyncMock(return_value=browser)) as launch,
        patch.object(auth, "new_context", AsyncMock(return_value=context)),
        patch.object(auth, "login_interactive", AsyncMock(return_value=SESSION)),
    ):
        assert await auth._online(WorkspaceConfig(APP), True, None) == ("VALID" if valid else "EXPIRED")
        assert [c.kwargs["headless"] for c in launch.call_args_list] == [False, True]
    assert (auth.STATE.read_bytes() != old) == valid
    assert not capsys.readouterr().out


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
        auth.require_approval(("button",), "sample")
