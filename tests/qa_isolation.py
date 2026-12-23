"""Run fictional comparisons with the grading material outside the host's filesystem."""

import json
import secrets
import subprocess
from pathlib import Path
from typing import BinaryIO

from dokimos.core.files import read_regular

ANSWERS = {
    "key.json",
    "reviews.json",
    "score.json",
    "source_baseline.json",
    "qa_rubric.json",
    "qa_baseline.json",
}


def verify_visible(roots: list[Path], sentinel: bytes) -> None:
    for root in roots:
        for file in root.rglob("*"):
            if file.is_symlink():
                raise ValueError("link in trial inputs")
            if file.is_file() and (
                file.name in ANSWERS or sentinel in read_regular(file, private=False, limit=32 * 1024 * 1024)
            ):
                raise ValueError("answer material exposed")


def sandbox(app: Path, plugin: Path, profile: Path) -> list[str]:
    home = Path.home()
    host = home / ".claude"
    base = plugin.parent
    args = [
        "/usr/bin/bwrap",
        "--die-with-parent",
        "--unshare-pid",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",  # noqa: S108 - private namespace mount
        "--tmpfs",
        "/run",
        "--dir",
        "/var",
        "--symlink",
        "/tmp",  # noqa: S108 - private namespace mount
        "/var/tmp",  # noqa: S108 - private namespace mount
    ]
    for path in ("/usr", "/opt", "/etc", "/sys", str(home / ".local/share/uv/python"), str(host)):
        args.extend(["--ro-bind", path, path])
    resolver = str(Path("/etc/resolv.conf").resolve(strict=True))
    args.extend(["--ro-bind", resolver, resolver])
    for name in ("bin", "lib", "lib64"):
        args.extend(["--symlink", f"usr/{name}", f"/{name}"])
    for name in ("projects", "backups", "debug", "todos", "session-env", "plans", "file-history", "tasks"):
        if not (host / name).is_dir():
            continue
        args.extend(["--tmpfs", str(host / name)])
    for item in (plugin, base / "acli", base / "fence.py", base / "read.py", app, profile):
        args.extend(["--bind" if item in (app, profile) else "--ro-bind", str(item), str(item)])
    return [*args, "--chdir", str(app), "--"]


def isolated(
    args: list[str], *, cwd: Path, env: dict[str, str], stdout: BinaryIO, timeout: int
) -> subprocess.CompletedProcess[bytes]:
    config = json.loads(args[args.index("--mcp-config") + 1])
    profile = Path(config["mcpServers"]["dokimos"]["env"]["HOME"])
    plugin = Path(args[args.index("--plugin-dir") + 1])
    output = Path(stdout.name).resolve().parent
    marker = secrets.token_hex(24)
    hidden = output / "isolation.check"
    hidden.write_text(marker)
    if marker in json.dumps(args):
        raise ValueError("answer in host prompt")
    verify_visible([plugin, cwd], marker.encode())
    guard = plugin.parent / "read.py"
    guard.write_text(READ_GUARD)
    index = args.index("--settings") + 1
    settings = json.loads(args[index])
    settings["hooks"]["PreToolUse"].append(
        dict(
            matcher="Read",
            hooks=[dict(type="command", command=f"/usr/bin/python3 -IS {guard} {cwd} {plugin}")],
        )
    )
    args[index] = json.dumps(settings)
    prefix = sandbox(cwd, plugin, profile)
    clean: dict[str, str] = {
        k: env[k] for k in ("HOME", "USER", "LANG", "PATH", "CLAUDE_CODE_DISABLE_AUTO_MEMORY") if k in env
    }
    probe = (
        "import os,sys; assert os.path.exists('.dokimos/config.toml'); "
        "assert all(not os.path.exists(name) for name in sys.argv[1:])"
    )
    subprocess.run(  # noqa: S603 - same namespace as the restricted host
        [*prefix, "/usr/bin/python3", "-IS", "-c", probe, str(hidden), str(Path(__file__).resolve())],
        check=True,
        timeout=15,
        env=clean,
    )
    return subprocess.run(  # noqa: S603 - restricted host
        [*prefix, *args], env=clean, stdout=stdout, timeout=timeout, check=False
    )


READ_GUARD = """import json,sys
from pathlib import Path
path=Path(json.load(sys.stdin)['tool_input']['file_path']).resolve()
if not any(path.is_relative_to(root) for root in sys.argv[1:]): sys.exit(2)
"""
