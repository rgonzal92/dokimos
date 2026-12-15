"""Compare two committed trees before merging. No checkout or plugin startup required."""

import argparse
import json
import re
import shutil
import subprocess
import tomllib

LINE_LIMIT = 10_000
MANIFEST = ".claude-plugin/plugin.json"
PROJECT = "pyproject.toml"
LOCK = "uv.lock"
RUNTIME = "lib/dokimos/__init__.py"
VERSION_FILES = (MANIFEST, PROJECT, LOCK, RUNTIME)

# Cover build_info() and the installed copy in test_marketplace_setup, including new file types.
SHIPPED = (
    "scripts/dokimos",
    ".mcp.json",
    "uv.lock",
    "pyproject.toml",
    "lib",
    ".claude-plugin",
    "skills",
    "hooks",
)


def git(*args: str) -> str:
    binary = shutil.which("git")
    if not binary:
        raise ValueError("Git is required")
    return subprocess.check_output(  # noqa: S603 - read-only commands, revisions resolved before use
        [binary, *args], text=True, stderr=subprocess.PIPE, timeout=15
    ).strip()


def commit(ref: str) -> str:
    if not ref:
        raise ValueError("missing commit")
    try:
        return git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"cannot resolve commit {ref}") from exc


def code_lines(text: str) -> int:
    return sum(bool(line.strip()) and not line.lstrip().startswith("#") for line in text.splitlines())


def production_lines(rev: str) -> int:
    files = git("ls-tree", "-r", "-z", "--full-tree", "--name-only", rev, "lib", "hooks")
    return sum(code_lines(git("show", f"{rev}:{name}")) for name in files.split("\0") if name.endswith(".py"))


def version(rev: str) -> tuple[int, ...]:
    return read_version({name: git("show", f"{rev}:{name}") for name in VERSION_FILES}, rev)


def read_version(files: dict[str, str], rev: str) -> tuple[int, ...]:
    manifest = json.loads(files[MANIFEST])
    value = manifest.get("version") if isinstance(manifest, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", value):
        raise ValueError(f"invalid plugin version at {rev}")
    project = tomllib.loads(files[PROJECT])["project"]
    packages = tomllib.loads(files[LOCK])["package"]
    locked = [p["version"] for p in packages if p["name"] == "dokimos"]
    source = files[RUNTIME]
    runtime = re.findall(r"""^__version__\s*=\s*["']([0-9.]+)["']\s*$""", source, re.MULTILINE)
    if project["version"] != value or locked != [value] or runtime != [value]:
        raise ValueError(f"Dokimos version mismatch at {rev}")
    return tuple(map(int, value.split(".")))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("candidate")
    args = parser.parse_args()
    try:
        base, candidate = commit(args.base), commit(args.candidate)
        if base == candidate:
            raise ValueError("supply distinct commits")
        try:
            git("merge-base", "--is-ancestor", base, candidate)
        except subprocess.CalledProcessError as exc:
            raise ValueError("base must be a verified ancestor of candidate") from exc
        old, new = version(base), version(candidate)
        if new < old:
            raise ValueError("plugin version cannot decrease")
        paths = [f":(top){name}" for name in SHIPPED]
        changed = git(
            "diff-tree", "-r", "--no-relative", "--no-renames", "--name-only", base, candidate, "--", *paths
        )
        if changed and new == old:
            raise ValueError(f"increase the plugin version for changes to {changed.splitlines()[0]}")
        total = production_lines(candidate)
        print(f"Production lines {total:,} / {LINE_LIMIT:,} ({total - production_lines(base):+,})")
        if total > LINE_LIMIT:
            raise ValueError("production line limit exceeded")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(f"{base} -> {candidate}: " + ("version increased" if changed else "no shipped changes"))


if __name__ == "__main__":
    main()
