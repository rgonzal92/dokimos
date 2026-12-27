"""Exercise the pre-merge check using only local Git objects."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from bump_version import bump
from check_release import GUARD_ASSETS, RECORD, VERSION_FILES, code_lines, runtime_record
from dokimos.surface import build_info
from sample_code import fixture_git

CHECK = Path(__file__).with_name("check_release.py")
SERVER = "lib/dokimos/surface/mcp_server.py"
MANIFEST = ".claude-plugin/plugin.json"


def put(root: Path, name: str, content: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def version(root: Path, value: str) -> None:
    put(root, MANIFEST, json.dumps({"version": value}))
    put(root, "pyproject.toml", f'[project]\nversion = "{value}"\n')
    put(root, "uv.lock", f'[[package]]\nname = "dokimos"\nversion = "{value}"\n')
    put(root, RECORD, runtime_record({n: (root / n).read_text() for n in ("uv.lock", "pyproject.toml")}))
    put(root, "lib/dokimos/__init__.py", f'__version__ = "{value}"\n')


def commit(root: Path) -> str:
    fixture_git(root, "add", "-A")
    fixture_git(root, "commit", "--allow-empty", "-m", "fixture")
    return fixture_git(root, "rev-parse", "HEAD")


def check(root: Path, *refs: str, error: str = "") -> str:
    result = subprocess.run(  # noqa: S603 - local script and isolated fixture
        [sys.executable, CHECK, *refs], cwd=root, capture_output=True, text=True, timeout=5
    )
    assert (result.returncode != 0) == bool(error), result.stderr
    if error:
        assert error in result.stderr, result.stderr
    return result.stdout


@pytest.fixture
def base(tmp_path: Path) -> str:
    version(tmp_path, "0.1.9")
    put(tmp_path, SERVER, 'tool("browser_snapshot", cursor=STRING)')
    put(tmp_path, "scripts/dokimos", "launcher")
    return commit(tmp_path)


def test_build_hash_of_shipped_files(tmp_path: Path) -> None:
    for name in (
        "scripts/dokimos",
        ".mcp.json",
        "uv.lock",
        "pyproject.toml",
        MANIFEST,
        SERVER,
        "lib/schema.sql",
        "lib/config.toml",
        "hooks/guard.py",
        "skills/setup/SKILL.md",
        "lib/folder.py/ignored.pyc",
        "lib/__pycache__/ignored.py",
        "tests/ignored.py",
    ):
        put(tmp_path, name, "fixture")
    # Recorded with build_info from d4d22c1.
    expected = "fadc8e816176314c15b8d9091506ffa2f9f01327df82839bae3f06e0535dd5bc"
    assert f"build={expected}" in build_info(tmp_path).split()


@pytest.mark.parametrize(
    ("path", "change"),
    [
        (SERVER, 'tool("browser_snapshot")'),
        (SERVER, 'tool("browser_snapshot", cursor=INTEGER)'),
        (SERVER, 'tool("snapshot", cursor=STRING)'),
        ("scripts/dokimos", "new launcher"),
        ("dist/map/map-report.mjs", "new bundled reader"),
        (".mcp.json", "{}"),
        ("skills/setup/SKILL.md", "setup"),
        ("hooks/guard.py", "# guard"),
        (".claude-plugin/marketplace.json", "{}"),
        ("pyproject.toml", '[project]\nversion = "0.1.9"\n# change'),
        ("uv.lock", '[[package]]\nname = "dokimos"\nversion = "0.1.9"\n# change'),
    ],
)
def test_requires_bump(tmp_path: Path, base: str, path: str, change: str) -> None:
    put(tmp_path, path, change)
    unchanged_version = commit(tmp_path)
    version(tmp_path, "0.1.10")
    bumped = commit(tmp_path)
    check(tmp_path, base, unchanged_version, error="increase")
    check(tmp_path, base, bumped)


def test_draft_skips_only_the_bump(tmp_path: Path, base: str) -> None:
    put(tmp_path, SERVER, 'tool("browser_snapshot")')
    put(tmp_path, "uv.lock", '[[package]]\nname = "dokimos"\nversion = "0.1.9"\n# change')
    unbumped = commit(tmp_path)
    check(tmp_path, base, unbumped, error="increase")
    assert "Production lines" in check(tmp_path, "--draft", base, unbumped)
    other = fixture_git(tmp_path, "commit-tree", "HEAD^{tree}", "-m", "unrelated")
    check(tmp_path, "--draft", base, other, error="ancestor")
    version(tmp_path, "0.1.8")
    check(tmp_path, "--draft", base, commit(tmp_path), error="decrease")


def test_tracked_changes(tmp_path: Path, base: str) -> None:
    check(tmp_path, base, commit(tmp_path))
    for path in ("tests/test_example.py", "README.md", "scripts/setup.sh"):
        put(tmp_path, path, "example")
    docs = commit(tmp_path)
    put(tmp_path, "lib/untracked.py", "# ignored")
    check(tmp_path, base, docs)
    (tmp_path / "lib/untracked.py").rename(tmp_path / "tests/ignored.py")
    (tmp_path / "scripts/dokimos").chmod(0o755)
    mode = commit(tmp_path)
    check(tmp_path, docs, mode, error="increase")
    (tmp_path / SERVER).rename(tmp_path / "moved.py")
    renamed = commit(tmp_path)
    check(tmp_path, mode, renamed, error="increase")
    check(tmp_path / "tests", mode, renamed, error="increase")


def test_requires_distinct_related_commits(tmp_path: Path, base: str) -> None:
    check(tmp_path, error="usage")
    check(tmp_path, "missing", "HEAD", error="commit")
    check(tmp_path, base, "HEAD", error="distinct")
    other = fixture_git(tmp_path, "commit-tree", "HEAD^{tree}", "-m", "unrelated")
    check(tmp_path, base, other, error="ancestor")


def test_only_python_docstrings_are_free() -> None:
    source = '''"""Module
notes."""
class Example:
    "Class notes"
    async def run(self):
        """Run notes."""
        def nested():
            ("Nested "
             "notes")
            return 1
        return nested()
'''
    assert code_lines(source) == 5
    assert code_lines('def f(): "notes"') == 1
    assert code_lines('"café"; run()') == 1
    assert code_lines('"""notes\nend"""; run()') == 1
    assert code_lines('"""notes"""  # comment') == 0
    assert code_lines('sql = """SELECT 1\nFROM t"""\n"later string"') == 3
    assert code_lines('f"hello {name}"\nb"bytes"') == 2


def test_working_budget(tmp_path: Path, base: str) -> None:
    put(tmp_path, ".gitignore", "lib/ignored.py\n")
    put(tmp_path, "lib/ignored.py", "pass\n")
    put(tmp_path, "hooks/new.py", '"""Notes."""\npass\npass\n')
    (tmp_path / SERVER).unlink()
    assert "3 / 34,000 (33,997 remaining)" in check(tmp_path / "lib", "--working-tree")
    check(tmp_path, "--working-tree", base, error="omit commit")
    put(tmp_path, "hooks/new.py", "pass\n" * 33_999)
    assert "34,000 / 34,000 (0 remaining)" in check(tmp_path, "--working-tree")
    put(tmp_path, "hooks/new.py", "pass\n" * 34_000)
    check(tmp_path, "--working-tree", error="line limit")


def test_production_growth(tmp_path: Path, base: str) -> None:
    version(tmp_path, "0.1.10")
    put(tmp_path, "hooks/extra.py", '   # comment\n\n"""Hook notes."""\n' + "pass\n" * 33_998)
    put(tmp_path, "tests/example.py", "pass\n")
    at_limit = commit(tmp_path)
    put(tmp_path, SERVER, "pass\npass\n")
    over_limit = commit(tmp_path)
    result = check(tmp_path / "tests", base, at_limit)
    assert "Production lines 34,000 / 34,000 (+33,998)" in result
    check(tmp_path, base, over_limit, error="line limit")


@pytest.mark.parametrize("bad", ["0.1", "0.1.10-beta", "0.1.010", "0.1.8"])
def test_invalid_or_lower_version(tmp_path: Path, base: str, bad: str) -> None:
    version(tmp_path, bad)
    check(tmp_path, base, commit(tmp_path), error="version")


@pytest.mark.parametrize("path", ["pyproject.toml", "uv.lock", "lib/dokimos/__init__.py"])
def test_version_drift(tmp_path: Path, base: str, path: str) -> None:
    version(tmp_path, "0.1.10")
    file = tmp_path / path
    file.write_text(file.read_text().replace("0.1.10", "0.1.9"))
    check(tmp_path, base, commit(tmp_path), error="version")


def test_bump(
    tmp_path: Path, base: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    other = '[[package]]\nname = "other"\nversion = "0.1.9"\n'
    lock = Path("uv.lock")
    lock.write_text(other + lock.read_text())
    bump("patch", dry_run=True)
    assert lock.read_text().count("0.1.9") == 2
    bump("patch", dry_run=False)
    assert lock.read_text().startswith(other) and 'version = "0.1.10"' in lock.read_text()
    # The release commit must stage every written file.
    written = capsys.readouterr().out
    assert all(name in written for name in (*VERSION_FILES, RECORD)), written
    check(tmp_path, base, commit(tmp_path))
    bump("1.0.0", dry_run=False)
    assert json.loads(Path(MANIFEST).read_text())["version"] == "1.0.0"
    check(tmp_path, base, commit(tmp_path))


def test_bump_rejects_drift_and_restores_on_error(
    tmp_path: Path, base: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    for invalid, message in (
        ("0.1.09", "invalid plugin version"),
        ("0.1.9", "version must increase"),
        ("0.1.8", "version must increase"),
        ("1.2", "use patch or a version like 1.2.3"),
    ):
        with pytest.raises(ValueError, match=message):
            bump(invalid, dry_run=False)
    lock = Path("uv.lock")
    lock.write_text(lock.read_text().replace("0.1.9", "0.1.8"))
    with pytest.raises(ValueError, match="mismatch"):
        bump("patch", dry_run=False)
    lock.write_text(lock.read_text().replace("0.1.8", "0.1.9"))
    replace = Path.replace

    def interrupt(source: Path, target: str) -> Path:
        if target == "uv.lock":
            raise OSError("interrupted")
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        bump("patch", dry_run=False)
    assert not fixture_git(tmp_path, "status", "--porcelain")


def test_exact_runtime_record(tmp_path: Path, base: str) -> None:
    version(tmp_path, "0.1.10")
    (tmp_path / RECORD).unlink()
    check(tmp_path, base, commit(tmp_path), error="runtime record")
    version(tmp_path, "0.1.10")
    with (tmp_path / "uv.lock").open("a") as f:
        f.write("\n")
    check(tmp_path, base, commit(tmp_path), error="runtime record")
    version(tmp_path, "0.1.10")
    put(tmp_path, RECORD, "{}")
    check(tmp_path, base, commit(tmp_path), error="runtime record")


def test_user_package_graph() -> None:
    root = CHECK.parents[1]
    files = {n: (root / n).read_text() for n in ("uv.lock", "pyproject.toml")}
    lock = files["uv.lock"]

    def key(data: str) -> str:
        return str(json.loads(runtime_record(files | {"uv.lock": data}))["fingerprint"])

    current = key(lock)
    assert current == key(lock.replace('name = "ruff"\nversion = "', 'name = "ruff"\nversion = "99.'))
    assert current != key(lock.replace('name = "greenlet"\nversion = "', 'name = "greenlet"\nversion = "99.'))
    assert current != key(lock.replace("sha256:", "sha256:9", 1))
    with pytest.raises(ValueError, match="Ambiguous"):
        key(lock + '\n[[package]]\nname = "greenlet"\n')
    with pytest.raises(ValueError, match="missing"):
        key(lock.replace('name = "greenlet"\nversion', 'name = "unknown"\nversion'))


def node_version(root: Path, value: str) -> None:
    for name in GUARD_ASSETS:
        put(root, name, "bundle")
    package = {"name": "dokimos", "version": value}
    put(root, "package.json", json.dumps(package))
    put(root, "package-lock.json", json.dumps({**package, "packages": {"": package}}))
    put(root, "src/version.ts", f'export const VERSION = "{value}";\n')
    put(root, "src/core/example.ts", "/* Test */\nexport const sample = 42;\n")


def test_mixed_release_and_cutover(tmp_path: Path, base: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    node_version(tmp_path, "0.1.9")
    bump("0.2.0", dry_run=False)
    mixed = commit(tmp_path)
    assert "TypeScript lines 2 / 34,000 (+2)" in check(tmp_path, base, mixed)
    assert json.loads(Path("package-lock.json").read_text())["packages"][""]["version"] == "0.2.0"
    for name in ("pyproject.toml", "uv.lock", "lib/dokimos/__init__.py", RECORD, SERVER):
        Path(name).unlink()
    bump("patch", dry_run=False)
    node = commit(tmp_path)
    assert "version increased" in check(tmp_path, mixed, node)
    put(tmp_path, "dist/guard.mjs", "changed")
    check(tmp_path, node, commit(tmp_path), error="increase")


@pytest.mark.parametrize("name", ["package.json", "package-lock.json", "src/version.ts"])
def test_node_drift(tmp_path: Path, base: str, name: str) -> None:
    version(tmp_path, "0.2.0")
    node_version(tmp_path, "0.2.0")
    path = tmp_path / name
    path.write_text(path.read_text().replace("0.2.0", "0.1.9"))
    check(tmp_path, base, commit(tmp_path), error="version mismatch")
    path.unlink()
    check(tmp_path, base, commit(tmp_path), error="incomplete")


def test_typescript_budget(tmp_path: Path, base: str) -> None:
    version(tmp_path, "0.2.0")
    node_version(tmp_path, "0.2.0")
    put(tmp_path, "src/new.ts", "// excluded\n\n" + "run();\n" * 33_998)
    assert "TypeScript lines 34,000 / 34,000 (0 remaining)" in check(tmp_path, "--working-tree")
    put(tmp_path, "src/new.ts", "run();\n" * 33_999)
    check(tmp_path, base, commit(tmp_path), error="line limit")


def test_node_release_requires_grammar(tmp_path: Path, base: str) -> None:
    version(tmp_path, "0.2.0")
    node_version(tmp_path, "0.2.0")
    (tmp_path / "dist/tree-sitter-bash.wasm").unlink()
    check(tmp_path, base, commit(tmp_path), error="Missing Guard")
