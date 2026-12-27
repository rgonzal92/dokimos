"""Exercise setup without installing packages into the developer's account."""

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from check_release import runtime_record
from dokimos import __version__
from dokimos.core.accessibility import scanner


def test_setup(tmp_path: Path) -> None:
    repo = tmp_path / "source tree"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    setup = scripts / "setup.sh"
    shutil.copy(Path(__file__).resolve().parents[1] / "scripts/setup.sh", setup)
    tools = tmp_path / "tools"
    tools.mkdir()
    uv = tools / "uv"
    uv.write_text("""#!/bin/sh
set -eu
test "$PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD" = 1
test "$*" = "sync --frozen --no-build --system-certs"
mkdir -p .venv/bin
echo '#!/bin/sh' > .venv/bin/dokimos
chmod +x .venv/bin/dokimos
""")
    uv.chmod(0o700)
    env = {"HOME": str(tmp_path), "PATH": str(tools) + os.pathsep + os.defpath}
    launcher = tmp_path / ".local/bin/dokimos"
    for _ in range(2):
        subprocess.run([setup], env=env, cwd=tmp_path, check=True, capture_output=True)  # noqa: S603 - the repo's setup script
        assert launcher.is_symlink() and launcher.resolve() == repo / ".venv/bin/dokimos"
    other = tmp_path / "other"
    existing = other / ".local/bin/dokimos"
    existing.parent.mkdir(parents=True)
    existing.write_text("preserve")
    result = subprocess.run([setup], env={**env, "HOME": str(other)}, cwd=tmp_path, capture_output=True)  # noqa: S603 - the repo's setup script
    assert result.returncode == 1 and existing.read_text() == "preserve"


def test_marketplace_setup(tmp_path: Path) -> None:
    """A disposable plugin cache and a fake uv exercise the approval boundary offline."""
    root = Path(__file__).resolve().parents[1]
    plugin = tmp_path / "plugin v1"
    data = tmp_path / "private data"
    app = tmp_path / "application project"
    tools = tmp_path / "tools"
    for folder in (plugin / "scripts", app, tools):
        folder.mkdir(parents=True)
    shutil.copy(root / "scripts/dokimos", plugin / "scripts")
    shutil.copytree(root / "lib", plugin / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    for name in (".claude-plugin", "skills", "hooks", "src"):
        shutil.copytree(root / name, plugin / name)
    for name in ("uv.lock", ".mcp.json", "pyproject.toml"):
        shutil.copy(root / name, plugin)

    for name in json.loads((root / "src/core/inventory.json").read_text()):
        (plugin / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(root / name, plugin / name)

    (tools / "uv").write_text("""#!/bin/sh
set -eu
test -f uv.lock
test "$PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD" = 1
if [ "$1" = python ]; then
    test "$*" = "python find --offline --no-python-downloads --system >=3.12"
    echo "$TEST_PYTHON"
    exit "$PYTHON_STATUS"
fi
test "$*" = "sync --frozen --no-dev --no-install-project --no-build --no-python-downloads --system-certs"
echo "$UV_PROJECT_ENVIRONMENT" >> "$HOME/syncs"
"$TEST_PYTHON" -IB "$RUNTIME_FIXTURE"
if [ "$SYNC_STATUS" = unsafe ]; then
    chmod g+w "$UV_PROJECT_ENVIRONMENT"/lib/python*/site-packages/greenlet-*.dist-info/METADATA
    exit 0
fi
exit "$SYNC_STATUS"
""")
    (tools / "uv").chmod(0o700)
    (tools / "node").symlink_to(shutil.which("node") or "node")
    for name in ("git", "python3", "google-chrome"):
        (tools / name).symlink_to(sys.executable)
    env = {
        "HOME": str(tmp_path),
        "PATH": str(tools) + os.pathsep + os.defpath,
        "TEST_PYTHON": sys.executable,
        "RUNTIME_FIXTURE": str(Path(__file__).with_name("runtime_fixture.py")),
        "PYTHON_STATUS": "0",
        "SYNC_STATUS": "0",
        "UV_PROJECT_ENVIRONMENT": str(app / ".venv"),
    }

    def invoke(*args: str, code: int = 0, project: Path = app) -> str:
        result = subprocess.run(  # noqa: S603 - isolated launcher fixture
            [plugin / "scripts/dokimos", data, project, *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == code, result.stderr
        if code:
            assert not result.stdout
        return (result.stderr if code else result.stdout).strip()

    def standby() -> None:
        result = subprocess.run(  # noqa: S603 - disposable launcher
            [plugin / "scripts/dokimos", data, app, "mcp"],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
            input='{"jsonrpc":"2.0","id":0,"method":"tools/call","params":{"name":"browser_reset"}}\n',
        )
        assert result.returncode == 0 and "/dokimos:setup" in result.stdout and not result.stderr

    syncs = tmp_path / "syncs"
    for prefix in ([], [data], [data, Path("relative")], [Path("relative"), app]):
        bad = subprocess.run(  # noqa: S603 - disposable launcher
            [plugin / "scripts/dokimos", *prefix], env=env, capture_output=True, text=True
        )
        assert bad.returncode == 1 and "absolute" in bad.stderr and "/dokimos:setup" in bad.stderr
        assert not bad.stdout and str(tmp_path) not in bad.stderr
    env["PYTHON_STATUS"] = "1"
    assert "Python 3.12" in invoke("--check", code=1)
    env["PYTHON_STATUS"] = "0"
    state, lock = invoke("--check").split()
    assert state == "APPROVAL_REQUIRED"
    for action in ("init", "doctor", "audit"):
        assert "/dokimos:setup" in invoke(action, code=1)
    standby()
    assert "approval" in invoke("--install", "wrong", code=1)
    assert not syncs.exists() and not any(app.iterdir()) and not data.exists()

    env["SYNC_STATUS"] = "3"
    invoke("--install", lock, code=3)
    standby()
    env["SYNC_STATUS"] = "0"
    with subprocess.Popen(  # noqa: S603 - disposable launch before approved installation
        [plugin / "scripts/dokimos", data, app, "mcp"],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as cold:
        assert cold.stdin and cold.stdout
        cold.stdin.write('{"jsonrpc":"2.0","method":"initialize","id":1}\n')
        cold.stdin.flush()
        assert '"serverInfo"' in cold.stdout.readline()
        assert invoke("--install", lock) == "READY"
        output, _ = cold.communicate(
            '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            '{"jsonrpc":"2.0","method":"tools/call","id":2,"params":'
            '{"name":"browser_snapshot","arguments":{"info_only":true}}}\n'
            '{"jsonrpc":"2.0","method":"ping","id":3}\n',
            timeout=10,
        )
        info, pong = output.splitlines()
        assert "installed=match" in info and '"id":3' in pong and cold.returncode == 0
    assert invoke("--check") == invoke("--install", lock) == "READY"
    failed, success = (Path(p) for p in syncs.read_text().splitlines())
    assert data.stat().st_mode & 0o777 == 0o700
    assert failed != success and failed.parent == success.parent == data
    assert not (failed / ".ready").exists() and (success / ".ready").exists()
    for project in (tmp_path / "missing project", tools / "uv"):
        error = invoke("init", code=1, project=project)
        assert "project directory" in error and str(tmp_path) not in error
    for supplied in (False, True):
        if supplied:
            env.update(
                CLAUDE_PLUGIN_ROOT=str(plugin), CLAUDE_PLUGIN_DATA=str(data), CLAUDE_PROJECT_DIR=str(app)
            )
        for message in (invoke("--help"), invoke(code=2), invoke("auth", code=2)):
            assert "scripts/dokimos <data-dir> <project-dir>" in message
            assert str(tmp_path) not in message
    assert not (app / ".dokimos").exists()

    # No global command, app Python files or active application environment may take precedence.
    (app / "dokimos.py").write_text("raise AssertionError")
    env["PYTHONPATH"] = str(app)
    assert "unrecognized arguments" in invoke("audit", "init", code=2)
    assert not (app / ".dokimos").exists()
    schema = plugin / "lib/dokimos/store/schema.sql"
    bundled = schema.read_bytes()
    schema.write_text("CREATE TABLE unexpected (id INTEGER);")
    assert "DatabaseError" in invoke("init", code=1)
    with closing(sqlite3.connect(app / ".dokimos/state.db")) as conn:
        assert conn.execute("SELECT name FROM sqlite_schema").fetchall() == []
        assert conn.execute("PRAGMA user_version").fetchone() == (0,)
    schema.write_bytes(bundled)
    assert "Workspace ready" in invoke("init")
    inventory = invoke("audit")
    assert inventory == f"version={__version__} status=readable files=0 pages=0 controls=0 hits=0 repairs=0"
    assert invoke("audit") == inventory
    work = app / ".dokimos"
    config = work / "config.toml"
    assert "--jira" in invoke("doctor", "--help")
    assert "test_files=0" in invoke("map", "sync")
    copy = app / "ticket.txt"
    copy.write_text("Example\nAcceptance Criteria: sample")
    assert "sample" in invoke("context", "TEST-1", "--paste", "@ticket.txt")
    custom = config.read_text() + "\n# Keep this setting\n"
    config.write_text(custom)
    for name in ("auth/state.enc", "runs/report.md"):
        (work / name).parent.mkdir(exist_ok=True)
        (work / name).write_text("preserve")
    invoke("finding", "add", "--route", "/item", "--title", "Keep me", "--symptom", "Example")

    from dokimos.surface import build_info
    from dokimos.surface.mcp_server import Server

    baseline = build_info()
    assert build_info(plugin) == baseline
    guide = Path("skills/test/verification.md")
    assert (plugin / guide).read_bytes() == (root / guide).read_bytes()
    terminal = plugin / "skills/map/terminal.md"
    text = terminal.read_text()
    assert "doctor" in text and "version and build hash" in text
    assert "README" not in text and "docs/" not in text
    assert "skills/map/terminal.md" in (plugin / "skills/map/SKILL.md").read_text()
    terminal.write_text(text + "\n")
    assert build_info(plugin) != baseline
    terminal.write_text(text)
    knowledge = (root / "docs/knowledge.md").read_text()
    assert "../skills/map/terminal.md" in knowledge and "../README.md#updates" in knowledge
    assert "## Updates" in (root / "README.md").read_text()
    example = text.split("```sh\n")[1].split("```")[0]

    def shortcut(launcher: Path, project: Path, *args: str) -> subprocess.CompletedProcess[str]:
        body = example.replace("'/path/to/active/plugin/scripts/dokimos'", shlex.quote(str(launcher)))
        body = body.replace("'/path/to/private/plugin/data'", shlex.quote(str(data)))
        body = body.replace("'/path/to/orders'", shlex.quote(str(project)))
        return subprocess.run(  # noqa: S603 - shipped example with synthetic arguments
            ["/bin/sh", "-c", body + '\norders_map "$@"', "sh", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )

    launcher = plugin / "scripts/dokimos"
    (app / "src").mkdir()
    (app / "src/view.js").write_text("import {read} from './missing'; function View(){return read()}")
    config.write_text(custom + '\n[[repos]]\nid="web"\nroot="src"\nrole="frontend"\n')
    assert "unresolved=1" in invoke("map", "sync")
    args = ("map", "unresolved", "--source", "1", "--files", "--reason", "no local target")
    result = shortcut(launcher, app, *args)
    assert result.returncode == 0 and "view.js" in result.stdout and result.stdout.strip() == invoke(*args)
    for failed_call in (
        shortcut(plugin / "gone", app, *args),
        shortcut(launcher, tmp_path / "absent", *args),
    ):
        assert failed_call.returncode == 1 and failed_call.stderr and not failed_call.stdout
        assert str(tmp_path) not in failed_call.stderr
    config.write_text(custom)
    audit = plugin / "skills/audit/SKILL.md"
    original = audit.read_bytes()
    assert original == (root / "skills/audit/SKILL.md").read_bytes()
    audit.write_bytes(original + b"\n")
    assert build_info(plugin) != baseline
    audit.write_bytes(original)
    assert baseline.startswith(f"Dokimos {__version__} build=")
    assert baseline.endswith("snapshot=scope,cursor,max_lines,find,info_only,snapshot_id")
    status = invoke("doctor")
    assert status.splitlines()[0] == baseline and "OK  axe-core" in status
    for name in ("axe.min.js", "LICENSE", "LICENSE-3RD-PARTY.txt", "NOTICE.md"):
        resource = plugin / "lib/dokimos/axe" / name
        asset = resource.read_bytes()
        resource.unlink()
        with pytest.raises(FileNotFoundError):
            scanner(resource.parent)
        resource.write_bytes(asset + b" ")
        with pytest.raises(ValueError, match="axe-core"):
            scanner(resource.parent)
        assert build_info(plugin) != baseline
        resource.write_bytes(asset)
    running = Server(work / "state.db", plugin=plugin)
    (plugin / "lib/generated.pyc").write_text("ignored")
    assert build_info(plugin) == baseline
    with (plugin / "skills/setup/SKILL.md").open("a") as stream:
        stream.write("\n")
    assert running.build == baseline != Server(work / "state.db", plugin=plugin).build == build_info(plugin)
    plugin = plugin.rename(tmp_path / "plugin v2")
    assert invoke("--check") == "READY"
    with (plugin / "uv.lock").open("a") as stream:
        stream.write("\n# updated\n")
    assert "Inconsistent" in invoke("--check", code=1)
    assert "Inconsistent" in invoke("--install", lock, code=1)

    def record() -> None:
        (plugin / "lib/dokimos/runtime.json").write_text(
            runtime_record({n: (plugin / n).read_text() for n in ("uv.lock", "pyproject.toml")})
        )

    (plugin / "lib/dokimos/runtime.json").write_text("{\n")
    assert "Check the Dokimos release" in invoke("--check", code=1)
    record()
    assert invoke("--check") == "READY"
    previous_plugin = tmp_path / "older plugin"
    shutil.copytree(plugin, previous_plugin)
    locked = plugin / "uv.lock"
    locked.write_text(re.sub(r'(name = "greenlet"\nversion = ")[^"]+', r"\g<1>99.1", locked.read_text()))
    record()
    state, changed = invoke("--check").split()
    assert state == "APPROVAL_REQUIRED" and changed != lock
    assert "approval" in invoke("--install", lock, code=1)
    standby()
    previous = {p: p.read_bytes() for p in data.glob("verified-*")}
    env["SYNC_STATUS"] = "unsafe"
    hint = invoke("--install", changed, code=1)
    assert "Python and package permissions" in hint and "chmod go-w" in hint
    unfinished = Path(syncs.read_text().splitlines()[-1])
    assert unfinished.is_dir() and not (unfinished / ".ready").exists()
    assert previous and {p: p.read_bytes() for p in data.glob("verified-*")} == previous
    env["SYNC_STATUS"] = "0"
    assert invoke("--install", changed) == "READY"
    assert len(syncs.read_text().splitlines()) == 4
    new_plugin = plugin
    other = tmp_path / "other application"
    other.mkdir()
    env["PYTHON_STATUS"] = "1"  # Neither release should need uv on repeat startup.
    for plugin in (previous_plugin, new_plugin, previous_plugin, new_plugin):
        assert "usage:" in invoke("--help", project=other if plugin == previous_plugin else app)
    assert len(list(data.glob("verified-*"))) == 2
    assert not any(other.iterdir())
    env["PYTHON_STATUS"] = "0"
    newest = Path(syncs.read_text().splitlines()[-1])
    receipt = next(p for p in data.glob("verified-*") if p.read_text().startswith(newest.name))
    receipt.write_text("")
    assert invoke("--check") == f"APPROVAL_REQUIRED {changed}"
    assert invoke("--install", changed) == "READY"
    assert invoke("--check") == "READY" and newest.is_dir()
    invoke("init")
    assert "Keep me" in invoke("finding", "list")
    assert config.read_text() == custom
    assert (work / "auth/state.enc").read_text() == (work / "runs/report.md").read_text() == "preserve"
    assert not any((folder / ".venv").exists() for folder in (app, plugin))
    assert not (plugin / ".dokimos").exists() and not (tmp_path / ".dokimos").exists()


def _launch(root: Path, data: Path, app: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - private fixture
        [root / "scripts/dokimos", data, app, *args],
        cwd=app,
        input='{"jsonrpc":"2.0","id":1,"method":"ping"}\n' if args == ("mcp",) else "",
        timeout=12,
        capture_output=True,
        text=True,
    )


def test_concurrent_receipt_verification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from dokimos.bootstrap import PLATFORM
    from runtime_fixture import fake_runtime
    from sample_code import workspace

    root = Path(__file__).resolve().parents[1]
    app = tmp_path / "app"
    workspace(app)
    tools = tmp_path / "tools"
    tools.mkdir()
    uv = tools / "uv"
    uv.write_text('#!/bin/sh\ntest "$1" = python || exit 4\necho "$BASE_PYTHON"\n')
    uv.chmod(0o700)
    (tools / "node").symlink_to(shutil.which("node") or "node")
    monkeypatch.setenv("PATH", str(tools) + ":" + os.defpath)
    monkeypatch.setenv("BASE_PYTHON", str(Path(sys.executable).resolve()))
    key = json.loads((root / "lib/dokimos/runtime.json").read_text())["fingerprint"]
    data = tmp_path / "data"
    folder = data / "runtime-existing"
    abi = fake_runtime(folder, root)
    (folder / ".ready").touch(mode=0o600)
    receipt = data / f"verified-{key}-{PLATFORM}-{abi}"
    receipt.write_text(f"{folder.name}\nstale\n")
    receipt.chmod(0o600)
    before = folder.stat().st_ctime_ns
    assert _launch(root, data, app, "--check").stdout.strip() == "READY"
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(_launch, root, data, app, "mcp") for _ in range(2)]
        calls = [job.result() for job in jobs]
    assert all(r.returncode == 0 and not r.stderr and '"result"' in r.stdout for r in calls), calls
    receipts = list(data.glob("verified-*"))
    assert len(receipts) == 1 and receipts[0].read_text().splitlines()[0] == folder.name
    assert folder.stat().st_ctime_ns == before
    with monkeypatch.context() as patch:
        patch.setenv("BASE_PYTHON", "missing")
        patch.setenv("TZ", "America/Chicago")
        assert _launch(root, data, app, "map", "sync").returncode == 0
        assert "/orders" in _launch(root, data, app, "find", "orders").stdout


def test_check_needs_node_for_the_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, tools = tmp_path / "app", tmp_path / "tools"
    app.mkdir()
    tools.mkdir()
    stubs = {
        "uv": f"echo {shlex.quote(str(Path(sys.executable).resolve()))}",
        "node": "exit 1",
    }
    for name, body in stubs.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o700)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.defpath)
    result = _launch(Path(__file__).resolve().parents[1], tmp_path / "data", app, "--check")
    assert result.returncode == 1 and not result.stdout
    assert "Node.js 24 or newer" in result.stderr


def test_damaged_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dokimos.bootstrap import PLATFORM
    from runtime_fixture import fake_runtime

    root = Path(__file__).resolve().parents[1]
    app = tmp_path / "app"
    app.mkdir()
    data = tmp_path / "data"
    folder = data / "runtime-damaged"
    abi = fake_runtime(folder, root)
    (folder / ".ready").touch(mode=0o600)
    key = json.loads((root / "lib/dokimos/runtime.json").read_text())["fingerprint"]
    receipt = data / f"verified-{key}-{PLATFORM}-{abi}"
    site = next((folder / "lib").glob("*/site-packages"))

    def rejected() -> None:
        receipt.write_text(f"{folder.name}\nstale\n")
        receipt.chmod(0o600)
        result = _launch(root, data, app, "--help")
        assert result.returncode != 0 and not result.stdout and "/dokimos:setup" in result.stderr
        assert '"result"' in _launch(root, data, app, "mcp").stdout
        assert receipt.read_text() == f"{folder.name}\nstale\n"

    # Match the hash in RECORD, but not the required package identity.
    metadata = next(site.glob("*.dist-info/METADATA"))
    record = metadata.with_name("RECORD")
    original = metadata.read_bytes()
    rows = record.read_text()

    def digest(content: bytes) -> str:
        return base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")

    wrong = original.replace(b"Version:", b"Invalid:")
    metadata.write_bytes(wrong)
    record.write_text(rows.replace(digest(original), digest(wrong)))
    rejected()
    record.write_text(rows)
    metadata.write_bytes(original)
    extra = site / "stray.pyc"
    extra.write_bytes(b"broken")
    rejected()
    extra.unlink()
    (folder / ".ready").unlink()
    (folder / ".ready").symlink_to(folder / "pyvenv.cfg")
    rejected()
    (folder / ".ready").unlink()
    (folder / ".ready").touch(mode=0o600)
    folder.chmod(0o777)
    rejected()
    folder.chmod(0o700)
    metadata.write_text("altered")
    rejected()
    (folder / "bin/python").unlink()
    (folder / "bin/python").symlink_to(app / "missing")
    rejected()
    tools = tmp_path / "only-tools"
    tools.mkdir()
    for name in ("git", "python3", "id", "uname", "sha256sum", "stat"):
        host = shutil.which(name)
        assert host
        (tools / name).symlink_to(host)
    monkeypatch.setenv("PATH", str(tools))
    result = _launch(root, data, app, "--help")
    assert not result.stdout and "Make uv available" in result.stderr


def test_receipt_recovery_and_python_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dokimos.bootstrap import PLATFORM
    from runtime_fixture import fake_runtime

    root = Path(__file__).resolve().parents[1]
    app = tmp_path / "app"
    app.mkdir()
    data = tmp_path / "data"
    folder = data / "runtime-alias"
    abi = fake_runtime(folder, root)
    data.chmod(0o2700)
    (folder / ".ready").touch(mode=0o600)
    key = json.loads((root / "lib/dokimos/runtime.json").read_text())["fingerprint"]
    receipt = data / f"verified-{key}-{PLATFORM}-{abi}"
    receipt.write_text(f"{folder.name}\nstale\n")
    receipt.chmod(0o600)
    home = tmp_path / "alias"
    home.mkdir(mode=0o700)
    base = Path(sys.executable).resolve()
    (home / base.name).symlink_to(base)
    config = folder / "pyvenv.cfg"
    config.write_text(f"home = {home}\nversion_info = 3.{sys.version_info.minor}.0\n")
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in ("id", "uname", "sha256sum", "stat"):
        host = shutil.which(tool)
        assert host
        (tools / tool).symlink_to(host)
    verifier = subprocess.run(  # noqa: S603 - optional offline interpreter, no downloads
        [
            shutil.which("uv") or "uv",
            "python",
            "find",
            "--offline",
            "--no-python-downloads",
            "--system",
            "3.13",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    uv = tools / "uv"
    uv.write_text('#!/bin/sh\ntest "$1" = python || exit 4\necho "$VERIFIER"\n')
    uv.chmod(0o700)
    monkeypatch.setenv("VERIFIER", verifier.stdout.strip() if not verifier.returncode else str(base))
    with monkeypatch.context() as isolated:
        isolated.setenv("PATH", str(tools))
        assert _launch(root, data, app, "mcp").returncode == 0
    valid = receipt.read_bytes()
    for name in (".", "bin", "bin/python", ".ready", "pyvenv.cfg"):
        ns = (folder / name).stat().st_ctime_ns % 1_000_000_000
        assert f".{ns:09d} +0000/".encode() in valid
    stale = folder.name.encode() + b"\nstale\n"
    receipt.write_bytes(stale)
    receipt.chmod(0o600)
    assert _launch(root, data, app, "--check").stdout.strip() == "READY"
    assert receipt.read_bytes() == stale
    assert _launch(root, data, app, "mcp").returncode == 0
    assert receipt.read_bytes() == valid and receipt.stat().st_mode & 0o777 == 0o600
    for content, mode in [(b"", 0o600), (valid, 0o644)]:
        receipt.write_bytes(content)
        receipt.chmod(mode)
        assert _launch(root, data, app, "--check").stdout.startswith("APPROVAL_REQUIRED ")
    receipt.write_bytes(stale)
    receipt.chmod(0o600)
    config.write_text(config.read_text().replace(".0\n", ".1\n"))
    assert _launch(root, data, app, "mcp").returncode == 0
    assert receipt.read_bytes() != valid
    backup = config.rename(folder / "original")
    config.symlink_to(backup)
    assert _launch(root, data, app, "--help").returncode != 0
    assert '"result"' in _launch(root, data, app, "mcp").stdout
    config.unlink()
    backup.rename(config)
    receipt.write_bytes(stale)
    receipt.chmod(0o600)
    for path in (data, tmp_path, next((folder / "lib").glob("*/site-packages/*.dist-info/METADATA"))):
        previous = path.stat().st_mode
        path.chmod(previous | 0o020)
        try:
            assert "chmod go-w" in _launch(root, data, app, "--check").stderr
        finally:
            path.chmod(previous)


def test_changed_release_cannot_publish_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    from dokimos import bootstrap

    plugin = tmp_path / "plugin"
    data = tmp_path / "data"
    app = tmp_path / "app"
    app.mkdir()
    (plugin / "lib/dokimos").mkdir(parents=True)
    for file in ("uv.lock", "pyproject.toml", "lib/dokimos/runtime.json"):
        shutil.copyfile(bootstrap.ROOT / file, plugin / file)
    monkeypatch.setattr(bootstrap, "ROOT", plugin)
    locked = plugin / "uv.lock"
    original = locked.read_bytes()
    lock = hashlib.sha256(original).hexdigest()

    # Only the disposable installer is on PATH besides standard system tools.
    installer = tmp_path / "uv"
    installer.write_text("""#!/bin/sh
set -eu
"$TEST_PYTHON" -IB "$RUNTIME_FIXTURE"
if [ "$CHANGE" = yes ]; then echo >> uv.lock; fi
""")
    installer.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.defpath)
    monkeypatch.setenv("TEST_PYTHON", sys.executable)
    monkeypatch.setenv("RUNTIME_FIXTURE", str(Path(__file__).with_name("runtime_fixture.py")))
    monkeypatch.setenv("CHANGE", "yes")

    def launch(mode: str) -> str:
        monkeypatch.setattr(sys, "argv", ["bootstrap", str(data), str(app), mode, lock, lock])
        bootstrap.main()
        return capfd.readouterr().out.strip()

    assert launch("--check") == f"APPROVAL_REQUIRED {lock}" and not data.exists()
    with pytest.raises(ValueError, match="Invalid runtime"):
        launch("--install")
    assert locked.read_bytes() != original
    assert not list(data.glob("runtime-*/.ready")) and not list(data.glob("verified-*"))

    locked.write_bytes(original)
    monkeypatch.setenv("CHANGE", "no")
    assert launch("--install") == "READY"
    receipt = next(data.glob("verified-*"))
    folder, saved = receipt.read_text().splitlines()
    assert saved == bootstrap.stamp(data / folder)
    assert launch("run") == folder
    (data / f"verified-blocked-{bootstrap.PLATFORM}-cp312").mkdir()
    before = set(data.iterdir())
    with pytest.raises(IsADirectoryError):
        bootstrap.publish(data / folder, "blocked", "cp312")
    assert set(data.iterdir()) == before
    (data / folder / ".ready").unlink()
    before = set(data.iterdir())
    with pytest.raises(subprocess.CalledProcessError):
        bootstrap.publish(data / folder, "missing", "cp312")
    assert set(data.iterdir()) == before
    assert launch("--check") == f"APPROVAL_REQUIRED {lock}"
    with pytest.raises(SystemExit, match="/dokimos:setup"):
        launch("run")


def test_init_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path))
    for tool in ("google-chrome", "microsoft-edge", "acli", "glab"):
        Path(tool).symlink_to(sys.executable)
    Path("nested").mkdir()
    Path("nested/jsconfig.json").touch()
    Path("jsconfig.json").symlink_to("nested/jsconfig.json")
    for name in ("tsconfig.json", "playwright.config.ts", "private.csproj"):
        Path(name).write_bytes(b"\xffprivate")
        Path(name).chmod(0)
    assert main(argv=["init"]) == 0
    output = capsys.readouterr().out
    assert "Workspace fresh" in output and "repos=0" in output
    assert "chrome, msedge" in output and "acli, glab" in output
    assert "tsconfig.json, playwright.config.*, *.csproj" in output
    assert "jsconfig.json" not in output and "private" not in output
    config = Path(".dokimos/config.toml")
    custom = (
        config.read_text().replace("app.example.test", "private.test")
        + """
[[repos]]
id = "web"
root = "private"
role = "frontend"
[standing_approval]
agency = "private"
allow = ["save"]
"""
    )
    config.write_text(custom)
    assert main(argv=["init"]) == 0
    output = capsys.readouterr().out
    assert "Workspace configured" in output and "repos=1" in output
    assert "standing_approval=yes" in output and "private" not in output
    assert config.read_text() == custom and not Path(".local/share/dokimos/profiles").exists()
