"""Hash local sources before opening the short SQLite write transaction."""

import shutil
import sqlite3
import subprocess
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from blake3 import blake3

from dokimos.core.config import Repo
from dokimos.core.models import Symbol
from dokimos.store import codemap_store as store
from dokimos.store import db

SKIP = {".git", ".dokimos", "node_modules", "dist", "build", "bin", "obj", ".venv"}
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".cs", ".graphql", ".gql"}


def git(root: Path, *args: str) -> str | None:
    exe = shutil.which("git")
    if exe:
        try:
            result = subprocess.run(  # noqa: S603 - callers supply fixed read-only Git operations
                [exe, *args], cwd=root, capture_output=True, timeout=15, encoding="utf-8", errors="replace"
            )
            if not result.returncode:
                return result.stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def _files(root: Path) -> Iterator[str]:
    tracked = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
    if tracked is not None:
        yield from sorted(set(tracked.split("\0")) - {""})
    else:
        for folder, dirs, files in root.walk():
            dirs[:] = sorted(set(dirs) - SKIP)
            for name in sorted(files):
                yield (folder / name).relative_to(root).as_posix()


def parse_file(path: str, role: str, source: str) -> tuple[list[Symbol], store.Seeds]:
    from ast_grep_py import SgRoot

    from dokimos.codemap import csharp, graphql, pwtest, typescript

    if path.endswith(".cs"):
        return csharp.extract(source), []
    if path.endswith((".graphql", ".gql")):
        return graphql.extract(source), []
    root = SgRoot(source, "tsx").root()
    if role == "tests" or ".spec." in path:
        return [], pwtest.extract(root)
    return typescript.extract(root), []


def sync_repos(conn: sqlite3.Connection, repos: tuple[Repo, ...], full: bool = False) -> dict[str, int]:
    old = {(r, p): h for r, p, h in conn.execute("SELECT repo_id,rel_path,blake3_hash FROM indexed_files")}
    previous = {
        r: (root, role, head)
        for r, root, role, head in conn.execute("SELECT repo_id,root,role,head_sha FROM repos")
    }
    updated = {}
    changes = []
    for repo in repos:
        root = Path(repo.root).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise NotADirectoryError(root)
        updated[repo.id] = (str(root), repo.role, git(root, "rev-parse", "HEAD"))
        for path in _files(root):
            file = root / path
            if file.suffix not in SUFFIXES or SKIP.intersection(Path(path).parts):
                continue
            if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(root):
                continue
            data = file.read_bytes()
            digest = blake3(data).hexdigest()
            if (
                not full
                and previous.get(repo.id, ())[:2] == updated[repo.id][:2]
                and old.get((repo.id, path)) == digest
            ):
                del old[repo.id, path]
                continue
            symbols, seeds = parse_file(path, repo.role, data.decode("utf-8-sig", errors="replace"))
            changes.append((repo.id, path, digest, file.suffix[1:], symbols, seeds))
    if changes or old or updated != previous or full:
        churn = Counter(
            (r.id, p)
            for r in repos
            for p in (
                git(
                    Path(updated[r.id][0]),
                    "log",
                    "--since=30 days ago",
                    "--format=",
                    "--name-only",
                    "-z",
                    "--relative",
                    "--",
                    ".",
                )
                or ""
            ).split("\0")
            if p
        )
        with db.write(conn):
            conn.executemany(
                "DELETE FROM repos WHERE repo_id=?", [(r,) for r in previous.keys() - updated.keys()]
            )
            conn.executemany(
                """INSERT INTO repos VALUES(?,?,?,?,?) ON CONFLICT(repo_id) DO UPDATE SET
                root=excluded.root,role=excluded.role,head_sha=excluded.head_sha,
                last_synced_ms=excluded.last_synced_ms""",
                [(key, *value, db.now_ms()) for key, value in updated.items()],
            )
            conn.executemany("DELETE FROM indexed_files WHERE repo_id=? AND rel_path=?", old.keys())
            for change in changes:
                store.index_file(conn, *change)
            store.link(conn, churn)
            store.seed_navigation(conn)
    return {
        "parsed": len(changes),
        "files": conn.execute("SELECT count(*) FROM indexed_files").fetchone()[0],
        "pages": conn.execute("SELECT count(DISTINCT page_id) FROM page_nodes").fetchone()[0],
        "locators": conn.execute("SELECT count(*) FROM locator_cache").fetchone()[0],
        "unresolved": conn.execute("SELECT count(*) FROM code_nodes WHERE kind='unresolved'").fetchone()[0],
    }
