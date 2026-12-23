"""Exercise the developer check with disposable environments."""

import os
import shutil
import subprocess
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check(repo: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - the repository's environment check
        [repo / "scripts/check-env"],
        cwd=repo.parent,
        env={"HOME": os.environ["HOME"], "PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_fresh_checkout(tmp_path: Path) -> None:
    repo = tmp_path / "new checkout"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/check-env", repo / "scripts")
    result = check(repo)
    assert result.returncode and ".venv" in result.stderr and "uv sync --locked" in result.stderr
    assert not (repo / ".venv").exists()


def synthetic_environment(env: Path) -> Path:
    venv.EnvBuilder(symlinks=True).create(env)
    tools = env / "bin"
    for tool in ("pytest", "ruff", "mypy", "pyright", "pylint", "vulture", "dokimos"):
        (tools / tool).symlink_to("/bin/true")
    return tools


def test_unlocked_environment(tmp_path: Path) -> None:
    tools = synthetic_environment(tmp_path / "empty")
    result = check(ROOT, UV_PROJECT_ENVIRONMENT=str(tools.parent))
    assert result.returncode and "locked dependencies" in result.stderr
    assert not list(tools.parent.rglob("*.dist-info"))


def test_shared_environment(tmp_path: Path) -> None:
    tools = synthetic_environment(tmp_path / "shared")
    for tool in ("uv", "chromium"):
        (tools / tool).symlink_to("/bin/true")
    env = {"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "UV_PROJECT_ENVIRONMENT": str(tools.parent)}
    launcher = tools / "dokimos"
    launcher.unlink()
    launcher.write_text(f"#!{tools}/python\nimport dokimos.surface.cli\n")
    launcher.chmod(0o700)
    for repo in (tmp_path / "intended", tmp_path / "other"):
        (repo / "scripts").mkdir(parents=True)
        shutil.copy(ROOT / "scripts/check-env", repo / "scripts")
        surface = repo / "lib/dokimos/surface"
        surface.mkdir(parents=True)
        (surface / "cli.py").touch()
    intended = tmp_path / "intended"
    link = next(tools.parent.glob("lib/python*/site-packages")) / "dokimos.pth"
    link.write_text(str(tmp_path / "other/lib"))
    result = check(intended, **env, PYTHONPATH=str(intended / "lib"))
    assert result.returncode and "dokimos" in result.stderr and "other" in result.stderr
    assert link.read_text() == str(tmp_path / "other/lib")
    link.write_text(str(intended / "lib"))
    result = check(intended, **env, PYTHONPATH=str(tmp_path / "other/lib"))
    assert result.returncode and "PYTHONPATH" in result.stderr and "other" in result.stderr
    result = check(intended, **env)
    assert result.returncode == 0, result.stderr
