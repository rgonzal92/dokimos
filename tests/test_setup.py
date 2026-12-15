"""Exercise setup without installing packages into the developer's account."""

import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from dokimos import __version__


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
        subprocess.run([setup], env=env, cwd=tmp_path, check=True, capture_output=True)  # noqa: S603
        assert launcher.is_symlink() and launcher.resolve() == repo / ".venv/bin/dokimos"
    other = tmp_path / "other"
    existing = other / ".local/bin/dokimos"
    existing.parent.mkdir(parents=True)
    existing.write_text("preserve")
    result = subprocess.run([setup], env={**env, "HOME": str(other)}, cwd=tmp_path, capture_output=True)  # noqa: S603
    assert result.returncode == 1 and existing.read_text() == "preserve"


def test_marketplace_setup(tmp_path: Path) -> None:
    """A disposable plugin cache and a fake uv exercise the approval boundary offline."""
    root = Path(__file__).resolve().parents[1]
    plugin = tmp_path / "plugin v1"
    data = tmp_path / "private data"
    app = tmp_path / "application project"
    tools = tmp_path / "tools"
    for folder in (plugin / "scripts", data, app, tools):
        folder.mkdir(parents=True)
    shutil.copy(root / "scripts/dokimos", plugin / "scripts")
    shutil.copytree(root / "lib", plugin / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    for name in (".claude-plugin", "skills", "hooks"):
        shutil.copytree(root / name, plugin / name)
    for name in ("uv.lock", ".mcp.json", "pyproject.toml"):
        shutil.copy(root / name, plugin)

    (tools / "uv").write_text("""#!/bin/sh
set -eu
test -f uv.lock
test "$PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD" = 1
if [ "$1" = python ]; then
    test "$*" = "python find --offline --no-python-downloads --system >=3.12"
    exit "$PYTHON_STATUS"
fi
test "$*" = "sync --frozen --no-dev --no-install-project --no-build --no-python-downloads --system-certs"
echo "$UV_PROJECT_ENVIRONMENT" >> "$HOME/syncs"
mkdir -p "$UV_PROJECT_ENVIRONMENT/bin"
printf '#!/bin/sh\\nexec "$TEST_PYTHON" "$@"\\n' > "$UV_PROJECT_ENVIRONMENT/bin/python"
chmod +x "$UV_PROJECT_ENVIRONMENT/bin/python"
exit "$SYNC_STATUS"
""")
    (tools / "uv").chmod(0o700)
    for name in ("git", "python3", "google-chrome"):
        (tools / name).symlink_to(sys.executable)
    env = {
        "HOME": str(tmp_path),
        "PATH": str(tools) + os.pathsep + os.defpath,
        "TEST_PYTHON": sys.executable,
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
    for action in ("init", "mcp", "doctor", "audit"):
        assert "/dokimos:setup" in invoke(action, code=1)
    assert "approval" in invoke("--install", "wrong", code=1)
    assert not syncs.exists() and not any(app.iterdir()) and not any(data.iterdir())

    env["SYNC_STATUS"] = "3"
    invoke("--install", lock, code=3)
    assert "/dokimos:setup" in invoke("mcp", code=1)
    env["SYNC_STATUS"] = "0"
    assert invoke("--install", lock) == "READY"
    assert invoke("--check") == invoke("--install", lock) == "READY"
    assert syncs.read_text().splitlines() == [str(data / f"runtime-{lock}")] * 2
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

    from unittest.mock import patch

    from dokimos.surface import build_info
    from dokimos.surface.mcp_server import Server

    baseline = build_info()
    assert build_info(plugin) == baseline
    guide = Path("skills/test/verification.md")
    assert (plugin / guide).read_bytes() == (root / guide).read_bytes()
    audit = plugin / "skills/audit/SKILL.md"
    original = audit.read_bytes()
    assert original == (root / "skills/audit/SKILL.md").read_bytes()
    audit.write_bytes(original + b"\n")
    assert build_info(plugin) != baseline
    audit.write_bytes(original)
    assert baseline.startswith(f"Dokimos {__version__} build=")
    assert baseline.endswith("snapshot=scope,cursor,max_lines,find")
    assert invoke("doctor").splitlines()[0] == baseline
    with patch("dokimos.surface.mcp_server.build_info", side_effect=lambda: build_info(plugin)):
        running = Server(work / "state.db")
        (plugin / "lib/generated.pyc").write_text("ignored")
        assert build_info(plugin) == baseline
        with (plugin / "skills/setup/SKILL.md").open("a") as stream:
            stream.write("\n")
        assert running.build == baseline != Server(work / "state.db").build == build_info(plugin)
    plugin = plugin.rename(tmp_path / "plugin v2")
    assert invoke("--check") == "READY"
    with (plugin / "uv.lock").open("a") as stream:
        stream.write("\n# updated\n")
    state, changed = invoke("--check").split()
    assert state == "APPROVAL_REQUIRED" and changed != lock
    assert "approval" in invoke("--install", lock, code=1)
    assert "/dokimos:setup" in invoke("mcp", code=1)
    assert invoke("--install", changed) == "READY"
    assert len(syncs.read_text().splitlines()) == 3
    invoke("init")
    assert "Keep me" in invoke("finding", "list")
    assert config.read_text() == custom
    assert (work / "auth/state.enc").read_text() == (work / "runs/report.md").read_text() == "preserve"
    assert not any((folder / ".venv").exists() for folder in (app, plugin))
    assert not (plugin / ".dokimos").exists() and not (tmp_path / ".dokimos").exists()
