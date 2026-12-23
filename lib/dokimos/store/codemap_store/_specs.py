"""Check cited Existing Tests and visited records against the saved map before relying on them."""

import os
import re
import sqlite3
from collections.abc import Callable, Iterable
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import msgspec
from blake3 import blake3

from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig
from dokimos.core.files import read_regular, regular_file
from dokimos.core.report import Visit
from dokimos.core.sanitize import evidence_text, shown
from dokimos.store.codemap_store import _base, _packet
from dokimos.store.codemap_store._batch import FileStat, Seeds, SpecTest, file_stat
from dokimos.store.codemap_store._queries import check_workspace
from dokimos.store.navigation import Spec, existing_tests, mapped_route


class SpecCitation(msgspec.Struct, frozen=True):
    """One test as a Context Packet cites it: `app:route`, `source:path`, line and short revision."""

    page: str
    file: str
    line: int
    revision: str


class FreshSpecs(msgspec.Struct, frozen=True):
    """The text behind each current citation, and the citations whose files were over the cap."""

    texts: dict[SpecCitation, str]
    omitted: tuple[SpecCitation, ...]


class AssertionSummary(msgspec.Struct, frozen=True):
    """What one Existing Test asserts in source, redacted, and how many more summaries were left out."""

    checks: tuple[str, ...]
    more: int


def read_assertions(conn: sqlite3.Connection, specs: Iterable[Spec]) -> dict[Spec, AssertionSummary]:
    """Look up saved assertion summaries without opening a test file.

    A test the map no longer describes is left out. An empty summary means the test has no direct assertion.
    """
    sql = "SELECT module_json FROM indexed_files WHERE repo_id=? AND rel_path=? AND blake3_hash GLOB ?"

    @cache
    def tests(repo: str, file: str, revision: str) -> dict[tuple[str, int], AssertionSummary]:
        found: dict[tuple[str, int], AssertionSummary] = {}
        row = conn.execute(sql, (repo, file, revision + "*")).fetchone() if revision else None
        for _, test in msgspec.json.decode(row[0], type=Seeds) if row and row[0] else ():
            if isinstance(test, SpecTest):
                key = evidence_text(test.title), test.line
                found.setdefault(key, AssertionSummary(test.checks, test.more))
        return found

    found = {spec: tests(spec.repo, spec.file, spec.revision).get((spec.title, spec.line)) for spec in specs}
    return {spec: summary for spec, summary in found.items() if summary}


def _site(
    conn: sqlite3.Connection, roots: dict[str, Path], cited: SpecCitation, pages: dict[int, list[Spec]]
) -> Spec | None:
    """Find the cited test on its Page in the saved map."""
    app, _, route = cited.page.partition(":")
    page = conn.execute("SELECT page_id FROM pages WHERE route_pattern=?", (route,)).fetchone()
    if not page or app not in roots or len(cited.revision) != 16:
        return None
    if page[0] not in pages:
        pages[page[0]] = existing_tests(conn, page[0])[1]
    for site in pages[page[0]]:
        if site.title != "[withheld]" and (cited.file, cited.line, cited.revision) == (
            f"{site.repo}:{site.file}",
            site.line,
            site.revision,
        ):
            return site
    return None


def _check_dependencies(conn: sqlite3.Connection, root: Path, site: Spec, read: Callable[..., Any]) -> None:
    deps = read(conn, "test_extraction")["files"][site.repo][site.file][1]
    if not isinstance(deps, dict) or len(deps) > 5:
        raise ValueError
    if not deps:
        return
    _, stats = read(conn, "source:stat:" + site.repo, schema=tuple[int, dict[str, FileStat]])
    sql = "SELECT rel_path FROM indexed_files WHERE repo_id=? AND blake3_hash=? LIMIT 2"
    for name, digest in deps.items():
        if not isinstance(name, str) or not isinstance(digest, str):
            raise ValueError
        if not digest and not name.startswith("."):
            continue
        [(file,)] = conn.execute(sql, (site.repo, digest))
        if Path(file).is_absolute():
            raise ValueError
        with regular_file(root / file) as fd:
            if file_stat(os.fstat(fd)) != stats[file]:
                raise ValueError


def _read(conn: sqlite3.Connection, root: Path, site: Spec, read: Callable[..., Any]) -> str:
    sql = """SELECT blake3_hash FROM indexed_files JOIN repos USING(repo_id)
        WHERE repo_id=? AND rel_path=? AND repos.last_synced_ms IS NOT NULL"""
    (digest,) = conn.execute(sql, (site.repo, site.file)).fetchone()
    if Path(site.file).is_absolute() or shown(site.file) != site.file or not site.line:
        raise ValueError
    _check_dependencies(conn, root, site, read)
    data = read_regular(root / site.file, limit=1024 * 1024, private=False)
    if digest != blake3(data).hexdigest() or site.revision != digest[:16]:
        raise ValueError
    return data.decode("utf-8-sig")


def read_fresh_specs(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, citations: Iterable[SpecCitation], *, max_files: int = 3
) -> FreshSpecs:
    """Read each cited test file that, with its imports, still matches the saved map.

    Opens at most `max_files` files and lists the citations it could not check. Unknown and stale
    citations are in neither list.
    """
    _, roots = check_workspace(conn, cfg)
    metadata = cache(_base.read_meta_json)
    pages: dict[int, list[Spec]] = {}
    texts: dict[str, str | None] = {}
    fresh: dict[SpecCitation, str] = {}
    omitted: dict[SpecCitation, None] = {}
    for cited in citations:
        if not (site := _site(conn, roots, cited, pages)):
            continue
        if cited.file not in texts:
            if len(texts) >= max_files:
                omitted[cited] = None
                continue
            try:
                texts[cited.file] = _read(conn, roots[site.repo], site, metadata)
            except (OSError, ValueError, KeyError, TypeError, IndexError):
                texts[cited.file] = None
        if (text := texts[cited.file]) is not None:
            fresh[cited] = text
    return FreshSpecs(fresh, tuple(omitted))


def verify_route(conn: sqlite3.Connection, visit: Visit, base: str) -> int:
    route = visit.live.route
    path = route.replace(":id", str(visit.number))
    sample = route.replace(":id", str(visit.example))
    if (
        not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*/:id(?:/[A-Za-z0-9_-]+)*", route)
        or not all(0 < n <= 999999999 for n in (visit.number, visit.example))
        or not path.startswith(urlsplit(base).path.rstrip("/") + "/")
        or mapped_route(conn, path) != route
        or mapped_route(conn, sample) != route
        or visit.live.identity
        or visit.live.prepare
        or bool(visit.frame) != bool(visit.live.frame_origin)
        or visit.frame
        and not re.fullmatch(r"#[A-Za-z_][\w-]{0,79}", visit.frame)
    ):
        raise SettingsError("Verify batch.visit route, frame and record against the mapped page.")
    stamp = _packet.saved_ms(conn)
    rows = conn.execute(
        """SELECT frame_chain FROM pages JOIN page_nodes USING(page_id)
           JOIN route_samples USING(route_pattern)
           WHERE route_pattern=? AND sample_path=? AND (
              (source='playwright' AND updated_ms=?) OR (source='browser' AND EXISTS (
                 SELECT 1 FROM indexed_files, json_each(module_json) AS seed
                 WHERE module_json LIKE '[%' AND json_extract(seed.value,'$[0]')=sample_path
                   AND json_type(seed.value,'$[1]') IN ('text','array')
              )))""",
        (route, sample, stamp),
    ).fetchall()
    if not stamp or len(rows) != 1 or rows[0][0] != visit.frame or visit.generation not in (0, stamp):
        raise SettingsError("Use a current batch.visit.example on one declared page with a matching frame.")
    return stamp
