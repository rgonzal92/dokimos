"""Hash local sources before opening the short SQLite write transaction."""

import os
import re
import shutil
import sqlite3
import subprocess
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import msgspec
from blake3 import blake3

from dokimos.codemap.modules import Bindings, Module, Resolver, describe
from dokimos.codemap.projects import Projects
from dokimos.core.config import KnowledgeInput, Repo, regular_file
from dokimos.core.models import Symbol
from dokimos.store import codemap_store as store
from dokimos.store import db, evidence

EXTRACTION_REVISION = 1
SKIP = {".git", ".dokimos", "node_modules", "dist", "build", "bin", "obj", ".venv"}
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".cs", ".graphql", ".gql"}
ASSETS = {".json", ".svg", ".png"}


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


def config_file(name: str) -> bool:
    return bool(re.fullmatch(r"(ts|js)config(?:\..+)?\.json", name))


def _present(file: Path) -> bool:
    # Only verify an explicit mapped filename. Never follow links or read excluded data.
    try:
        with regular_file(file):
            return True
    except (OSError, ValueError):
        return False


def _inputs(root: Path) -> Iterator[str]:
    for path in _files(root):
        file = root / path
        if SKIP.intersection(Path(path).parts):
            continue
        if file.suffix not in SUFFIXES and file.suffix not in ASSETS:
            continue
        if file.parent.resolve() != file.parent:
            continue
        if file.is_symlink():
            if config_file(file.name):
                yield path
        elif file.is_file():
            yield path


def _test(path: str, role: str) -> bool:
    return not path.endswith((".cs", ".graphql", ".gql")) and (role == "tests" or ".spec." in path)


def parse_file(
    path: str, role: str, source: str, bindings: Bindings | None = None
) -> tuple[list[Symbol], store.Seeds, int]:
    from ast_grep_py import SgRoot

    from dokimos.codemap import csharp, graphql, pwtest, typescript

    if path.endswith(".cs"):
        return csharp.extract(source), [], 0
    if path.endswith((".graphql", ".gql")):
        return graphql.extract(source), [], 0
    root = SgRoot(source, "tsx").root()
    if _test(path, role):
        return [], *pwtest.extract(root)
    return typescript.extract(root, bindings), [], 0


class MapChanged(ValueError):
    """Transient conflict while assembling a generation."""


def sync_repos(
    conn: sqlite3.Connection,
    repos: tuple[Repo, ...],
    full: bool = False,
    knowledge: tuple[KnowledgeInput, ...] = (),
) -> dict[str, int]:
    generation = evidence.meta(conn, evidence.GENERATION)
    upgrade = evidence.meta(conn, "knowledge:revision") != str(evidence.REVISION)
    manifest: list[tuple[str, str, str]] = []
    versions: dict[Path, tuple[int, int, int]] = {}
    probes: dict[Path, bool] = {}
    old = {(r, p): h for r, p, h in conn.execute("SELECT repo_id,rel_path,blake3_hash FROM indexed_files")}
    previous = {
        r: (root, role, head)
        for r, root, role, head in conn.execute("SELECT repo_id,root,role,head_sha FROM repos")
    }
    row = conn.execute("SELECT value FROM meta WHERE key='test_extraction'").fetchone()
    meta = msgspec.json.decode(row[0]) if row else {}
    prior = meta.get("files", {}) if meta.get("revision") == EXTRACTION_REVISION else {}
    files: dict[str, dict[str, int]] = {}
    updated = {}
    changes = []
    prior_modules = msgspec.json.decode(
        (None if upgrade or full else evidence.meta(conn, "source:interfaces")) or "{}",
        type=dict[str, dict[str, Module]],
    )
    interfaces: dict[str, dict[str, Module]] = {}
    aliases: dict[tuple[str, str], dict[str, list[tuple[str, str]]]] = {}
    errors: dict[tuple[str, str], dict[str, str]] = {}
    configs = []
    reused = 0
    for repo in repos:
        root = Path(repo.root).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise NotADirectoryError(root)
        updated[repo.id] = (str(root), repo.role, git(root, "rev-parse", "HEAD"))
        modules = interfaces[repo.id] = {}
        settings: dict[str, bytes] = {}
        assets: set[str] = set()
        pending: dict[str, tuple[str, bytes | None]] = {}
        for path in _inputs(root):
            file = root / path
            info = file.lstat()
            versions[file] = (info.st_ino, info.st_size, info.st_ctime_ns)
            if file.suffix in ASSETS and not config_file(file.name):
                assets.add(path)
                configs.append((repo.id, path, "asset"))
                continue
            if path.endswith(".json"):
                data = b""
                if not file.is_symlink():
                    with regular_file(file) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
                        data = stream.read(262145)
                configs.append((repo.id, path, blake3(data).hexdigest()))
                settings[path] = data if len(data) <= 262144 else b""
                continue
            data = file.read_bytes()
            digest = blake3(data).hexdigest()
            manifest.append((repo.id, path, digest))
            test = _test(path, repo.role)
            same = (
                not full
                and (test or not upgrade)
                and previous.get(repo.id, ())[:2] == updated[repo.id][:2]
                and old.get((repo.id, path)) == digest
            )
            if test:
                counts = files.setdefault(repo.id, {})
                same = same and path in prior.get(repo.id, {})
                if same:
                    counts[path] = prior[repo.id][path]
            elif file.suffix in {".ts", ".tsx", ".js", ".jsx"}:
                cached = prior_modules.get(repo.id, {}).get(path)
                if same and cached is not None:
                    modules[path] = cached
                else:
                    same = False
                    modules[path] = describe(data.decode("utf-8-sig", errors="replace"))
            pending[path] = (digest, None if same else data)

        def excluded(candidate: str, base: Path = root) -> bool:
            path = Path(candidate)
            if path.suffix not in {".ts", ".tsx", ".js", ".jsx"} or SKIP.intersection(path.parts):
                return False
            target = base / path
            if target not in probes:
                probes[target] = _present(target)
            return probes[target]

        resolver = Resolver(Projects(settings, modules, assets, excluded), modules)
        for path, (digest, raw) in pending.items():
            file = root / path
            binding = None
            if path in modules:
                binding = resolver.bind(path)
                aliases[repo.id, path] = binding.aliases
                errors[repo.id, path] = binding.errors
                signature = evidence.fingerprint(
                    binding.imports,
                    binding.lazy,
                    binding.operations,
                    binding.project_error,
                    # Only hook extraction consumes errors. All other failures are relinked below.
                    sorted(
                        ref
                        for name, ref in binding.imports.items()
                        if name.startswith("use") and ref in binding.errors
                    ),
                    binding.wrapped,
                    binding.routes,
                    binding.bases,
                    sorted(binding.documents),
                )
                if raw is None and signature != modules[path].signature:
                    raw = file.read_bytes()
                modules[path].signature = signature
            if raw is None:
                del old[repo.id, path]
                reused += 1
                continue
            symbols, seeds, skipped = parse_file(
                path, repo.role, raw.decode("utf-8-sig", errors="replace"), binding
            )
            if _test(path, repo.role):
                files[repo.id][path] = skipped
            changes.append((repo.id, path, digest, file.suffix[1:], symbols, seeds))
    roots = {name: Path(data[0]) for name, data in updated.items()}
    configured = {repo.id: Path(repo.root).expanduser() for repo in repos}

    def load(spec: KnowledgeInput) -> evidence.Entry:
        source = evidence.citation_root(spec, roots, configured)
        return evidence.load_entry(spec, roots[spec.repo], source)

    entries = []
    gaps: list[tuple[str, str]] = []
    hashes = {(repo, path): digest for repo, path, digest in manifest}
    for spec in knowledge:
        try:
            entry = load(spec)
        except FileNotFoundError:
            reason = "missing file"
        except (OSError, evidence.UnsafeEvidence):
            reason = "unsafe file"
        except evidence.StaleSource:
            reason = "stale line or digest"
        except ValueError:
            reason = "invalid record"
        else:
            if (spec.source_repo or spec.purpose == "link") and hashes.get(
                (spec.source_repo or spec.repo, entry.fact.source)
            ) != entry.fact.digest:
                reason = "unindexed source"
            else:
                entries.append(entry)
                continue
        gaps.append((spec.id, reason))
    published = evidence.publish(conn, entries)
    fingerprint = evidence.fingerprint(
        evidence.REVISION,
        updated,
        manifest,
        configs,
        knowledge,
        published,
        gaps,
        sorted(str(file) for file, present in probes.items() if present),
    )
    refresh = (
        bool(changes)
        or bool(old)
        or updated != previous
        or full
        or meta.get("revision") != EXTRACTION_REVISION
        or fingerprint != generation
    )
    if refresh:
        log_args = ("log", "--since=30 days ago", "--format=", "--name-only", "-z", "--relative", "--", ".")
        churn: Counter[tuple[str, str]] = Counter()
        history = {}
        for key, (folder, _, _) in updated.items():
            log = git(Path(folder), *log_args)
            if log is None:
                history[key] = "unavailable"
                continue
            paths = [p for p in log.split("\0") if p]
            history[key] = "available" if paths else "empty"
            churn.update((key, p) for p in paths)
        # Check inputs after the slow parse/history pass and serialize competing publications.
        current = {Path(folder) / path for folder, _, _ in updated.values() for path in _inputs(Path(folder))}
        if current != versions.keys() or any(_present(p) != present for p, present in probes.items()):
            raise MapChanged("Map inputs changed")
        for file, stamp in versions.items():
            info = file.lstat()
            if stamp != (info.st_ino, info.st_size, info.st_ctime_ns):
                raise MapChanged("Map inputs changed")
        with db.write(conn):
            if (
                evidence.meta(conn, evidence.GENERATION) != generation
                or evidence.publish(conn, entries) != published
            ):
                raise MapChanged("Concurrent map update")
            for entry in entries:
                if load(entry.spec) != entry:
                    raise MapChanged("Evidence changed")
            evidence.put(conn, evidence.GENERATION, fingerprint)
            evidence.put(conn, "knowledge:revision", str(evidence.REVISION))
            evidence.put(conn, "knowledge:inputs", evidence.fingerprint(knowledge))
            evidence.put(conn, evidence.PUBLISHED, published)
            evidence.put(conn, "knowledge:gaps", msgspec.json.encode(gaps).decode())
            conn.executemany(
                "DELETE FROM repos WHERE repo_id=?", [(r,) for r in previous.keys() - updated.keys()]
            )
            saved = db.now_ms()
            evidence.put(conn, "source:history", msgspec.json.encode((saved, history)).decode())
            conn.executemany(
                """INSERT INTO repos VALUES(?,?,?,?,?) ON CONFLICT(repo_id) DO UPDATE SET
                root=excluded.root,role=excluded.role,head_sha=excluded.head_sha,
                last_synced_ms=excluded.last_synced_ms""",
                [(key, *value, saved) for key, value in updated.items()],
            )
            conn.executemany("DELETE FROM indexed_files WHERE repo_id=? AND rel_path=?", old.keys())
            for change in changes:
                store.index_file(conn, *change)
            evidence.put(conn, "source:interfaces", msgspec.json.encode(interfaces).decode())
            store.link(
                conn,
                churn,
                {e.fact.subject for e in entries},
                aliases,
                errors,
            )
            meta = dict(
                revision=EXTRACTION_REVISION, files=files, seeded_controls=store.seed_navigation(conn)
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta VALUES('test_extraction',?)",
                (msgspec.json.encode(meta).decode(),),
            )
    unresolved, failed = conn.execute(
        """SELECT (SELECT count(*) FROM code_nodes WHERE kind='unresolved'),
                  coalesce((SELECT json_array_length(value) FROM meta WHERE key='source:aliases'),0)"""
    ).fetchone()
    return {
        **({"knowledge_gaps": len(gaps)} if gaps else {}),
        "parsed": len(changes),
        "history_refreshed": int(refresh),
        "reused": reused,
        "test_files": sum(map(len, files.values())),
        "skipped_unbound": sum(sum(d.values()) for d in files.values()),
        "seeded_controls": meta.get("seeded_controls", 0),
        "files": conn.execute("SELECT count(*) FROM indexed_files").fetchone()[0],
        "pages": conn.execute("SELECT count(DISTINCT page_id) FROM page_nodes").fetchone()[0],
        "locators": conn.execute("SELECT count(*) FROM locator_cache").fetchone()[0],
        "unresolved": unresolved,
        "alias": failed,
        "warnings": unresolved + failed,
    }
