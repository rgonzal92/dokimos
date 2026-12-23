"""Exercise the developer check with disposable environments."""

import os
import shutil
import subprocess
import sys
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


def test_incomplete_environment(tmp_path: Path) -> None:
    tools = tmp_path / "shared/bin"
    tools.mkdir(parents=True)
    (tools / "python").symlink_to(sys.executable)
    result = check(ROOT, UV_PROJECT_ENVIRONMENT=str(tools.parent))
    assert result.returncode and "pytest" in result.stderr
    assert list(tools.iterdir()) == [tools / "python"]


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
    (tools / "uv").symlink_to("/bin/true")
    for name in ("git", "dirname"):
        (tools / name).symlink_to(Path("/usr/bin") / name)
    env = {"PATH": str(tools), "UV_PROJECT_ENVIRONMENT": str(tools.parent)}
    result = check(ROOT, **env)
    assert result.returncode and "Chromium" in result.stderr
    (tools / "chromium").symlink_to("/bin/false")
    env["PATH"] += os.pathsep + os.environ["PATH"]
    (tools / "pytest").unlink()
    (tools / "pytest").symlink_to("/bin/false")
    result = check(ROOT, **env)
    assert result.returncode and "pytest" in result.stderr
    (tools / "pytest").unlink()
    (tools / "pytest").symlink_to("/bin/true")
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


def test_guard_python_requires_tomllib(tmp_path: Path) -> None:
    (tmp_path / "python3").symlink_to("/bin/false")
    result = check(ROOT, PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert result.returncode and "tomllib" in result.stderr
