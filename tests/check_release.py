"""Compare committed releases or preview the production line budget locally."""

import argparse
import ast
import hashlib
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

LINE_LIMIT = 34_000
MANIFEST = ".claude-plugin/plugin.json"
PROJECT = "pyproject.toml"
LOCK = "uv.lock"
RUNTIME = "lib/dokimos/__init__.py"
RECORD = "lib/dokimos/runtime.json"
VERSION_FILES = (MANIFEST, PROJECT, LOCK, RUNTIME)
PACKAGE = "package.json"
NPM_LOCK = "package-lock.json"
NODE_RUNTIME = "src/version.ts"
NODE_FILES = (PACKAGE, NPM_LOCK, NODE_RUNTIME)
GUARD_ASSETS = (
    "dist/guard.mjs",
    "dist/web-tree-sitter.wasm",
    "dist/tree-sitter-bash.wasm",
    "dist/guard-LICENSES.txt",
)

# Cover build_info() and the installed copy in test_marketplace_setup, including new file types.
SHIPPED = (
    *NODE_FILES,
    *GUARD_ASSETS,
    "dist/map",
    "src",
    "scripts/node-runtime.mjs",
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
    # Python reports column offsets in UTF-8 bytes. Keep code sharing a line with a docstring.
    lines = text.encode().split(b"\n")
    for scope in ast.walk(ast.parse(text)):
        if not isinstance(scope, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if ast.get_docstring(scope, clean=False) is None:
            continue
        doc = scope.body[0]
        first = doc.lineno - 1
        last = (doc.end_lineno or doc.lineno) - 1
        before = lines[first][: doc.col_offset]
        after = lines[last][doc.end_col_offset :].lstrip(b" \t;")
        lines[first : last + 1] = [b""] * (last - first + 1)
        lines[first] = before
        lines[last] += after
    return sum(bool(line.strip()) and not line.lstrip().startswith(b"#") for line in lines)


def production_lines(rev: str | None) -> tuple[int, int]:
    root = Path(git("rev-parse", "--show-toplevel"))
    folders = ("lib", "hooks", "src")
    if rev:
        files = git("ls-tree", "-r", "-z", "--full-tree", "--name-only", rev, *folders)
    else:
        files = git("-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard", *folders)
    python = 0
    typescript = {}
    for name in files.split("\0"):
        is_ts = name.startswith("src/") and name.endswith((".ts", ".mts", ".cts", ".tsx"))
        if not is_ts and not name.endswith(".py"):
            continue
        path = root / name
        if not rev:
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("unexpected symlink in production files")
            if not path.is_file():
                continue
        source = raw_file(rev, name) if rev else path.read_text(encoding="utf-8")
        if is_ts:
            typescript[name] = source
        else:
            python += code_lines(source)
    if not typescript:
        return python, 0
    checker = Path(__file__).resolve().parents[1] / "scripts/check-source.ts"
    count = subprocess.check_output(  # noqa: S603 - fixed counter, source passed as data
        [shutil.which("node") or "node", checker, "--count"],
        input=json.dumps(typescript),
        text=True,
        timeout=15,
    )
    return python, int(count)


def working_lines() -> int:
    return production_lines(None)[0]


def check_lines(candidate: str | None = None, base: str | None = None) -> None:
    old = production_lines(base) if base else (0, 0)
    for label, total, previous in zip(
        ("Production", "TypeScript"), production_lines(candidate), old, strict=True
    ):
        if not total and not previous:
            continue
        change = f"{total - previous:+,}" if base else f"{LINE_LIMIT - total:,} remaining"
        print(f"{label} lines {total:,} / {LINE_LIMIT:,} ({change})")
        if total > LINE_LIMIT:
            raise ValueError(f"{label} line limit exceeded")


def version(rev: str) -> tuple[int, ...]:
    names = git("ls-tree", "--full-tree", "-r", "--name-only", rev, "--", *VERSION_FILES, *NODE_FILES)
    files = {name: raw_file(rev, name) for name in names.splitlines()}
    value = read_version(files, rev)
    if PACKAGE in files:
        assets = git("ls-tree", "--full-tree", "-r", rev, "--", *GUARD_ASSETS)
        regular = {line.split("\t")[1] for line in assets.splitlines() if line.startswith("100644 blob ")}
        if set(GUARD_ASSETS) != regular:
            raise ValueError(f"Missing Guard bundle or grammar at {rev}")
    return value


def node_versions(files: dict[str, str]) -> list[str]:
    package = json.loads(files[PACKAGE])
    lock = json.loads(files[NPM_LOCK])
    root = lock["packages"][""]
    if any(item["name"] != "dokimos" for item in (package, lock, root)):
        raise ValueError("Unexpected npm package name")
    source = re.findall(r'^export const VERSION = "([0-9.]+)";$', files[NODE_RUNTIME], re.MULTILINE)
    if len(source) != 1:
        raise ValueError("Invalid TypeScript version")
    return [package["version"], lock["version"], root["version"], *source]


def read_version(files: dict[str, str], rev: str) -> tuple[int, ...]:
    manifest = json.loads(files[MANIFEST])
    value = manifest.get("version") if isinstance(manifest, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", value):
        raise ValueError(f"invalid plugin version at {rev}")
    python = set(VERSION_FILES[1:]).intersection(files)
    node = set(NODE_FILES).intersection(files)
    if len(python) not in (0, 3) or len(node) not in (0, 3) or not (python or node):
        raise ValueError(f"incomplete version files at {rev}")
    if node and any(v != value for v in node_versions(files)):
        raise ValueError(f"Dokimos version mismatch at {rev}")
    if not python:
        return tuple(map(int, value.split(".")))
    project = tomllib.loads(files[PROJECT])["project"]
    packages = tomllib.loads(files[LOCK])["package"]
    locked = [p["version"] for p in packages if p["name"] == "dokimos"]
    source = files[RUNTIME]
    runtime = re.findall(r"""^__version__\s*=\s*["']([0-9.]+)["']\s*$""", source, re.MULTILINE)
    if project["version"] != value or locked != [value] or runtime != [value]:
        raise ValueError(f"Dokimos version mismatch at {rev}")
    return tuple(map(int, value.split(".")))


def runtime_record(files: dict[str, str]) -> str:
    """Fingerprint what frozen, no-dev sync installs. Never put registry URLs in the record."""
    project = tomllib.loads(files[PROJECT])
    lock = tomllib.loads(files[LOCK])
    packages = {item["name"]: item for item in lock["package"]}
    if len(packages) != len(lock["package"]):
        raise ValueError("Ambiguous locked packages")
    root = packages["dokimos"]
    requires = project["project"].get("requires-python")
    if (
        set(lock) - {"version", "revision", "requires-python", "resolution-markers", "package"}
        or lock.get("version", 1) != 1
        or lock.get("revision", 5) != 5
        or requires != lock.get("requires-python")
        or project.get("tool", {}).get("uv")
        or root.get("source", {"editable": "."}) != {"editable": "."}
        or set(root) - {"name", "version", "source", "dependencies", "metadata", "dev-dependencies"}
        or set(project.get("dependency-groups", {})) - {"dev"}
    ):
        raise ValueError("Review unsupported runtime installation rules")
    direct = root.get("dependencies", [])
    if sorted(p["name"] for p in direct) != sorted(
        re.split(r"[<=>]", d)[0] for d in project["project"].get("dependencies", [])
    ):
        raise ValueError("Project dependencies disagree with lock")
    pending = list(direct)
    runtime = {}
    while pending:
        edge = pending.pop()
        name = edge["name"]
        if set(edge) - {"name", "marker"} or edge.get("marker", "") not in (
            "",
            "implementation_name != 'PyPy'",
            "platform_python_implementation != 'PyPy'",
        ):
            raise ValueError("Unsupported dependency rule")
        if name in runtime:
            continue
        item = packages.get(name)
        if (
            not item
            or set(item) - {"name", "version", "source", "wheels", "sdist", "dependencies"}
            or set(item["source"]) != {"registry"}
            or not item.get("wheels")
            or not re.fullmatch("[a-z0-9]+(-[a-z0-9]+)*", name)
            or not re.fullmatch(r"[0-9][a-zA-Z0-9.+!-]*", item["version"])
        ):
            raise ValueError("Unsupported or missing runtime dependency")
        runtime[name] = item
        pending.extend(item.get("dependencies", []))
    rules = [
        requires,
        sorted(direct, key=lambda dep: dep["name"]),
        runtime,
        "frozen-no-dev-no-project-no-build-v1",
    ]
    fingerprint = hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()
    data = {
        "fingerprint": fingerprint,
        "lock": hashlib.sha256(files[LOCK].encode()).hexdigest(),
        "project": hashlib.sha256(files[PROJECT].encode()).hexdigest(),
        "packages": {name: item["version"] for name, item in sorted(runtime.items())},
    }
    return json.dumps(data, indent=2) + "\n"


def raw_file(rev: str, name: str) -> str:
    return subprocess.check_output(  # noqa: S603 - resolved revision and fixed file
        [shutil.which("git") or "git", "show", f"{rev}:{name}"], timeout=10, stderr=subprocess.PIPE
    ).decode()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--working-tree", action="store_true", help="Preview the production line budget")
    parser.add_argument("--draft", action="store_true", help="Skip the version bump for a draft pull request")
    parser.add_argument("base", nargs="?")
    parser.add_argument("candidate", nargs="?")
    args = parser.parse_args()
    try:
        if args.working_tree:
            if args.base or args.candidate:
                parser.error("omit commit arguments for a working tree preview")
            check_lines()
            return
        if not args.base or not args.candidate:
            parser.error("supply base and candidate commits")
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
        # A draft may push work in progress; the bump and its record are checked when it is ready.
        if changed and new == old and not args.draft:
            raise ValueError(f"increase the plugin version for changes to {changed.splitlines()[0]}")
        if git("ls-tree", "--full-tree", candidate, "--", PROJECT):
            expected = runtime_record({name: raw_file(candidate, name) for name in (PROJECT, LOCK)})
            if not args.draft and (
                not git("ls-tree", "--full-tree", candidate, "--", RECORD)
                or raw_file(candidate, RECORD) != expected
            ):
                raise ValueError("Missing or stale runtime record. Regenerate with the version bump.")
        check_lines(candidate, base)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, SyntaxError) as exc:
        parser.error(str(exc))
    print(f"{base} -> {candidate}: " + ("version increased" if changed else "no shipped changes"))


if __name__ == "__main__":
    main()
