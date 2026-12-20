"""Private workspace-scoped Evidence Declaration lifecycle behind store.codemap_store."""

import json
import re
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

import msgspec
from blake3 import blake3

from dokimos.core import SettingsError
from dokimos.core.config import KnowledgeInput, Repo, WorkspaceConfig
from dokimos.core.files import read_allowlist
from dokimos.core.files import read_regular as _read
from dokimos.core.sanitize import PRIVATE
from dokimos.core.sanitize import shown as safe
from dokimos.store import db
from dokimos.store.codemap_store._general import CHECKPOINTS, Scope

LABEL = re.compile(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,63}")
REVISION = 12
PUBLISHED = "knowledge:published"
GENERATION = "knowledge:generation"
CODE_LEAD = "Code Lead"
OBSERVED = "observed"
GAP_REASONS = frozenset(
    {"missing file", "unsafe file", "stale line or digest", "invalid record", "unindexed source", "offline"}
)


class Condition(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    op: Literal["all", "any", "not", "eq", "min", "max", "present"]
    key: str = ""
    value: str | int | bool | None = None
    terms: tuple["Condition", ...] = ()

    def __post_init__(self) -> None:
        if self.op in {"all", "any", "not"}:
            if (
                self.key
                or self.value is not None
                or not self.terms
                or (self.op == "not" and len(self.terms) != 1)
            ):
                raise ValueError("Invalid condition group")
        else:
            check_label(self.key)
            if self.terms or ((self.op == "present") != (self.value is None)):
                raise ValueError("Invalid condition")
            if self.op in {"min", "max"} and type(self.value) is not int:
                raise ValueError("Expected numeric bound")
            check_value(self.value)

    def render(self) -> str:
        if self.terms:
            return self.op + "(" + ", ".join(t.render() for t in self.terms) + ")"
        return f"{self.key} {self.op}" + (f" {self.value}" if self.value is not None else "")

    def keys(self) -> set[str]:
        return {self.key} if self.key else set().union(*(term.keys() for term in self.terms))


def check_label(value: str) -> None:
    if not LABEL.fullmatch(value) or PRIVATE.search(value):
        raise ValueError("Use short non-sensitive labels")


def check_value(value: str | int | bool | None) -> None:
    if isinstance(value, str):
        check_label(value)
    elif type(value) is int and abs(value) > 9999:
        raise ValueError("Use a small rule boundary")


class Record(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    subject: str
    relation: Literal[
        "displays",
        "requires",
        "allows",
        "denies",
        "clears",
        "changes",
        "minimum",
        "maximum",
        "precedes",
        "maps",
        "activates",
        "fails",
        "depends",
        "observed",
        "returns",
    ]
    target: str
    scope: str
    reason: str
    source: str
    line: int
    digest: str
    when: Condition | None = None
    bound: int | None = None
    role: str = ""
    build: str = ""
    general: Scope | None = None

    def links_target(self) -> bool:
        return not self.general and self.relation in {"requires", "depends", "precedes", "maps"}

    def __post_init__(self) -> None:
        for value in (self.target, self.reason, self.scope, self.role or "all", self.build or "any"):
            check_label(value)
        if self.general:
            for name in self.general.prerequisites:
                check_label(name)
            if (
                (self.subject, self.relation) != ("Page", "requires")
                or self.target not in CHECKPOINTS
                or not self.role
                or not self.build
                or self.when
            ):
                raise ValueError("Check the General QA Requirement")
        check_value(self.bound)
        if (self.relation in {"minimum", "maximum"}) != (self.bound is not None):
            raise ValueError("Invalid boundary")
        if not (LABEL.fullmatch(self.subject) or re.fullmatch(r"[\w.-]+:[\w./-]+#[\w.]+", self.subject)):
            raise ValueError("Use a qualified definition or setting")
        if len(self.subject) > 180 or PRIVATE.search(self.subject) or ".." in self.subject:
            raise ValueError("Unsafe subject")
        if (
            not re.fullmatch(r"(?:[\w-]+/)*[\w.-]+\.(?:md|tsx?|jsx?|cs|graphql|gql)", self.source)
            or PRIVATE.search(self.source)
            or self.source.startswith(".")
            or len(self.source) > 180
            or not re.fullmatch("[0-9a-f]{64}", self.digest)
            or not 1 <= self.line <= 1_000_000
        ):
            raise ValueError("Invalid source reference")
        if self.when and len(self.when.render()) > 320:
            raise ValueError("Condition too large")


class Entry(msgspec.Struct, frozen=True, omit_defaults=True):
    spec: KnowledgeInput
    fact: Record
    grant: str
    supported: tuple[str, ...] = ()

    def matches(self, keys: set[str], sites: set[str]) -> bool:
        if self.fact.general:
            return not sites.isdisjoint(self.supported)
        return self.fact.subject in keys or self.fact.subject in sites

    def current(
        self, conn: sqlite3.Connection, root: Path, cfg: WorkspaceConfig, env: "WorkspaceEnv"
    ) -> "Entry":
        if not (scope := self.fact.general):
            return self
        if (
            cfg.app.base_url != scope.application
            or not cfg.app.allowed(scope.application)
            or db.meta(conn, "knowledge:proposal:" + self.spec.id) != self.grant
            or load_entry(self.spec, root, env=env) != self
            or not (pages := scope.supported(conn, self.spec.repo))
        ):
            raise StaleSource
        return msgspec.structs.replace(self, supported=pages)


def format_claim(entry: Entry, label: str) -> str:
    f = entry.fact
    scope = "/".join(filter(None, [f.scope, f.role, f.build]))
    if g := f.general:
        pages = ", ".join(entry.supported or g.include)
        omitted = ", ".join(g.exclude) or "none"
        return (
            f"General QA [{entry.spec.id} {scope}] {f.target} · {CHECKPOINTS[f.target]} · {g.application} "
            f"include {pages} · exclude {omitted} · needs {', '.join(g.prerequisites)} "
            f"({safe(entry.spec.repo + ':' + f.source)}:{f.line}) {entry.grant if entry.supported else ''}"
        )
    bound = f" {f.bound}" if f.bound is not None else ""
    cond = " if " + f.when.render() if f.when else ""
    return (
        f"{label} [{entry.spec.id} {scope}] {safe(f.subject)} {f.relation} {f.target}{bound}{cond}"
        f" because {f.reason} ({safe((entry.spec.source_repo or entry.spec.repo) + ':' + f.source)}:{f.line})"
    )


class EvidenceGap(msgspec.Struct, frozen=True):
    text: str
    flag: Literal["withheld", "stale"]


class UnsafeEvidence(ValueError):
    pass


class WorkspaceEnv(msgspec.Struct, frozen=True):
    workspace_dir: Path | None = None
    read_grants: Callable[[], set[str]] | None = None
    preview: Callable[[str], None] | None = None

    def cwd(self) -> str:
        return str(self.workspace_dir if self.workspace_dir is not None else Path.cwd())

    def grants(self) -> set[str]:
        if self.read_grants is not None:
            return self.read_grants()
        try:
            return read_allowlist("knowledge.allow")
        except (OSError, ValueError):
            return set()


DEFAULT_ENV = WorkspaceEnv()
_STALE_GAP = EvidenceGap("Missing or stale evidence input. Check declarations.", "stale")
_WITHHELD_GAP = EvidenceGap("Evidence withheld. Check declarations.", "withheld")


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate evidence field")
    return result


def _depth(value: object, level: int = 0) -> None:
    if level > 16:
        raise ValueError("Evidence nesting limit")
    if isinstance(value, dict):
        for child in value.values():
            _depth(child, level + 1)
    if isinstance(value, list):
        for child in value:
            _depth(child, level + 1)


class StaleSource(ValueError):
    pass


def _citation_root(
    spec: KnowledgeInput, roots: Mapping[str, Path], configured: Mapping[str, Path]
) -> Path | None:
    if not spec.source_repo:
        return None
    if (
        spec.purpose not in {"contract", "setting"}
        or not re.fullmatch(r"[\w.-]+", spec.source_repo)
        or spec.source_repo not in roots
        or roots[spec.repo] == roots[spec.source_repo]
    ):
        raise ValueError("Invalid source repository")
    for name in (spec.repo, spec.source_repo):
        path = configured[name].absolute()
        if any(p.is_symlink() for p in (path, *path.parents)) or path.resolve() != roots[name]:
            raise UnsafeEvidence("Linked evidence repository")
    return roots[spec.source_repo]


def identity(
    spec: KnowledgeInput, fact: Record, root: Path, source: Path | None, env: WorkspaceEnv = DEFAULT_ENV
) -> str:
    # Keep the original four-part grant byte-for-byte for existing approvals.
    if fact.general:
        return db.fingerprint(env.cwd(), str(root), spec, fact, CHECKPOINTS[fact.target])
    if source is None:
        return db.fingerprint(env.cwd(), str(root), spec, fact)
    return db.fingerprint(env.cwd(), str(root), str(source), spec, fact)


def load_entry(
    spec: KnowledgeInput, root: Path, source_root: Path | None = None, env: WorkspaceEnv = DEFAULT_ENV
) -> Entry:
    if bool(spec.source_repo) != (source_root is not None):
        raise ValueError("Missing citation root")
    try:
        data = json.loads(_read(root / spec.file, limit=16384), object_pairs_hook=_unique)
        _depth(data)
        fact = msgspec.convert(data, type=Record)
    except RecursionError as exc:
        raise ValueError("Evidence nesting limit") from exc
    if fact.general and spec.purpose != "requirement":
        raise ValueError("General rules require personal review")
    if spec.purpose == "requirement" and not fact.source.endswith(".md"):
        raise ValueError("Pin the reviewed specification")
    if spec.purpose == "observation" and not fact.build:
        raise ValueError("Observation requires build")
    if spec.purpose == "link" and fact.source.endswith(".md"):
        raise ValueError("A Code Lead needs a code anchor")
    if source_root and fact.source.endswith(".md"):
        raise ValueError("Cross-repository citations need code")
    source = _read((source_root or root) / fact.source, limit=2_000_000, private=False)
    if blake3(source).hexdigest() != fact.digest or fact.line > len(source.splitlines()):
        raise StaleSource("Stale evidence source")
    return Entry(spec, fact, identity(spec, fact, root, source_root, env))


class Publication(msgspec.Struct, frozen=True):
    generation: str
    roots: dict[str, Path]
    active: list[Entry]


class Prepared(msgspec.Struct, frozen=True):
    entries: list[Entry]
    gaps: list[tuple[str, str]]
    active: list[Entry]
    published: str


def prepare(
    conn: sqlite3.Connection,
    specs: tuple[KnowledgeInput, ...],
    repos: tuple[Repo, ...],
    roots: Mapping[str, Path],
    manifest: list[tuple[str, str, str]],
    env: WorkspaceEnv = DEFAULT_ENV,
) -> Prepared:
    configured = {repo.id: Path(repo.root).expanduser() for repo in repos}
    offline = configured.keys() - roots.keys()
    hashes = {(repo, path): digest for repo, path, digest in manifest}
    entries: list[Entry] = []
    gaps: list[tuple[str, str]] = []
    for spec in specs:
        if spec.repo in offline or spec.source_repo in offline:
            gaps.append((spec.id, "offline"))
            continue
        try:
            entry = load_entry(spec, roots[spec.repo], _citation_root(spec, roots, configured), env)
        except FileNotFoundError:
            reason = "missing file"
        except (OSError, UnsafeEvidence):
            reason = "unsafe file"
        except StaleSource:
            reason = "stale line or digest"
        except ValueError:
            reason = "invalid record"
        else:
            if ":" in entry.fact.subject and entry.fact.subject.partition(":")[0] in offline:
                reason = "offline"
            elif (spec.source_repo or spec.purpose == "link") and hashes.get(
                (spec.source_repo or spec.repo, entry.fact.source)
            ) != entry.fact.digest:
                reason = "unindexed source"
            else:
                entries.append(entry)
                continue
        gaps.append((spec.id, reason))
    active = publish(conn, entries, env)
    return Prepared(entries, gaps, active, msgspec.json.encode(active).decode())


def verify_entries(
    entries: list[Entry], repos: tuple[Repo, ...], roots: Mapping[str, Path], env: WorkspaceEnv = DEFAULT_ENV
) -> bool:
    configured = {repo.id: Path(repo.root).expanduser() for repo in repos}
    try:
        return all(
            load_entry(e.spec, roots[e.spec.repo], _citation_root(e.spec, roots, configured), env) == e
            for e in entries
        )
    except (OSError, ValueError):
        return False


def publish(conn: sqlite3.Connection, entries: list[Entry], env: WorkspaceEnv = DEFAULT_ENV) -> list[Entry]:
    allowed = env.grants() if entries else set()
    active = []
    for entry in entries:
        if entry.spec.purpose in {"contract", "setting"}:
            active.append(entry)
        elif db.meta(conn, "knowledge:proposal:" + entry.spec.id) == entry.grant and (
            entry.spec.purpose == "link" or entry.grant in allowed
        ):
            active.append(entry)
    return active


def _saved_gaps(conn: sqlite3.Connection, unpublished: int) -> dict[EvidenceGap, None]:
    try:
        rejected = msgspec.json.decode(db.meta(conn, "knowledge:gaps") or "[]", type=list[tuple[str, str]])
    except msgspec.DecodeError:
        return {_STALE_GAP: None}
    gaps: dict[EvidenceGap, None] = {}
    if rejected:
        gaps[_STALE_GAP] = None
    if unpublished > len(rejected):
        gaps[_WITHHELD_GAP] = None
    return gaps


def read_entries(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    roots: Mapping[str, Path],
    env: WorkspaceEnv = DEFAULT_ENV,
    published: list[Entry] | None = None,
) -> tuple[list[tuple[Entry, str]], list[EvidenceGap]]:
    configured = {repo.id: Path(repo.root).expanduser() for repo in cfg.repos}
    if published is None:
        published = msgspec.json.decode(db.meta(conn, PUBLISHED) or "[]", type=list[Entry])
    allowed = env.grants() if published else set()
    result: list[tuple[Entry, str]] = []
    gaps = _saved_gaps(conn, len(cfg.knowledge) - len(published))
    for entry in published:
        spec = entry.spec
        if spec not in cfg.knowledge or spec.repo not in roots:
            raise ValueError("Unconfigured evidence")
        try:
            source = _citation_root(spec, roots, configured)
            entry = entry.current(conn, roots[spec.repo], cfg, env)
        except (OSError, ValueError):
            gaps[_STALE_GAP] = None
            continue
        if (
            source
            and not conn.execute(
                "SELECT 1 FROM indexed_files WHERE repo_id=? AND rel_path=? AND blake3_hash=?",
                (spec.source_repo, entry.fact.source, entry.fact.digest),
            ).fetchone()
        ):
            gaps[_STALE_GAP] = None
            continue
        if identity(spec, entry.fact, roots[spec.repo], source, env) != entry.grant:
            raise ValueError("Invalid stored evidence")
        if spec.purpose in {"setting", "contract"}:
            label = "declared, code confirmation missing"
        elif spec.purpose == "link":
            label = CODE_LEAD
        elif entry.grant not in allowed:
            gaps[_WITHHELD_GAP] = None
            continue
        else:
            label = {"requirement": "expected", "observation": OBSERVED}[spec.purpose]
        result.append((entry, label))
    return result, list(gaps)


def propose(
    conn: sqlite3.Connection,
    generation: str,
    roots: Mapping[str, Path],
    specs: tuple[KnowledgeInput, ...],
    file: Path,
    env: WorkspaceEnv = DEFAULT_ENV,
) -> str:
    requested = file.resolve(strict=True)
    matched = [s for s in specs if roots[s.repo] / s.file == requested]
    if len(matched) != 1:
        raise SettingsError("Choose one configured evidence file.")
    spec = matched[0]
    if not generation or spec.purpose in {"setting", "contract"} or spec.source_repo:
        raise ValueError("Expected a local review proposal")
    entry = load_entry(spec, roots[spec.repo], env=env)
    with db.write(conn):
        if entry.spec.purpose == "link":
            row = conn.execute(
                "SELECT blake3_hash FROM indexed_files WHERE repo_id=? AND rel_path=?",
                (entry.spec.repo, entry.fact.source),
            ).fetchone()
            if not row or row[0] != entry.fact.digest:
                raise ValueError("Refresh before recording a Code Lead")
        if generation != db.meta(conn, GENERATION):
            raise ValueError("Map changed")
        db.put(conn, "knowledge:proposal:" + entry.spec.id, entry.grant)
    if env.preview and entry.fact.general:
        env.preview(format_claim(entry, "proposal"))
    return entry.grant
