"""The only remote operations are GET requests for releases, deployments and their merge requests."""

import os
import re
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from threading import Timer
from urllib.parse import quote

import msgspec

from dokimos.core.config import GitLabComponent, WorkspaceConfig
from dokimos.core.report import ID, Deployment, DeploymentHistory, known_revision
from dokimos.core.sanitize import clean, mask

type Runner = Callable[[list[str], float], subprocess.CompletedProcess[bytes]]

_LIMIT = 4 * 1024 * 1024
_MERGES = 100
_LINKS = 100
_KEY = re.compile(r"(?<!\w)[A-Z][A-Z0-9_]*-[0-9]+(?!\w)")
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_UNCHECKED = re.compile(r"(?:[-+*]|[0-9]+[.)])[ \t]+\[[ \t]+\]")
_UNDONE = re.compile(
    r"revert|roll(?:ed|s|ing)?[ -]?back|known issue|unresolved"
    r"|(?:\bnot|n['’]t)\s+(?:(?:yet|fully)\s+)?(?:been\s+)?"
    r"(?:fixed|included|resolved|deployed|done|shipped)\b"
    r"|\bdeferred(?:\s+(?:to|until|for)\b|[ \t]*(?:[.,:;!)*`\]\n]|$))"
    r"|still (?:open|wrong|broken|fail)",
    re.I,
)
_QUIET = {
    "NO_PROMPT": "1",
    "GLAB_CHECK_UPDATE": "false",
    "GLAB_SEND_TELEMETRY": "false",
    "GLAB_ENABLE_CI_AUTOLOGIN": "false",
}
_AMBIENT_TOKENS = {"GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN", "CI_JOB_TOKEN"}


class _Unread(Exception):
    """GitLab gave no usable answer. The text is fixed and safe to display."""


class _Commit(msgspec.Struct):
    title: str = ""


class _Job(msgspec.Struct):
    tag: bool = False
    commit: _Commit | None = None


class _Environment(msgspec.Struct):
    name: str


class _Deployed(msgspec.Struct):
    id: int
    sha: str
    ref: str
    status: str
    environment: _Environment
    deployable: _Job | None = None


class _Merge(msgspec.Struct):
    title: str
    state: str
    source_branch: str = ""
    merge_commit_sha: str | None = None
    squash_commit_sha: str | None = None
    sha: str | None = None


class _ReleaseCommit(_Commit):
    id: str = ""


class _Release(msgspec.Struct):
    tag_name: str
    name: str | None = None
    description: str | None = None
    released_at: datetime | None = None
    upcoming_release: bool = False
    commit: _ReleaseCommit | None = None


def _kill(proc: subprocess.Popen[bytes]) -> None:
    with suppress(OSError):
        os.killpg(proc.pid, signal.SIGKILL)


def _glab(args: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    """Run glab in its own process group, so a stuck or flooding one stops with its children."""
    exe = shutil.which("glab")
    if not exe:
        raise FileNotFoundError
    end = time.monotonic() + timeout
    environment = {name: os.environ[name] for name in os.environ if name not in _AMBIENT_TOKENS} | _QUIET
    with subprocess.Popen(  # noqa: S603 - validated arguments and fixed read-only actions
        [exe, *args],
        cwd="/",
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as proc:
        timer = Timer(timeout, _kill, [proc])
        timer.start()
        try:
            data = proc.stdout.read(_LIMIT + 1) if proc.stdout else b""
            if len(data) <= _LIMIT:
                proc.wait()
        finally:
            _kill(proc)
            timer.cancel()
    if len(data) <= _LIMIT and time.monotonic() >= end:
        raise subprocess.TimeoutExpired(exe, timeout)
    return subprocess.CompletedProcess(args, 0 if len(data) > _LIMIT else proc.returncode, data)


class _Project(msgspec.Struct, frozen=True):
    """One configured component, with the time left to read it."""

    target: GitLabComponent
    stop: float
    observed_ms: int
    clock: Callable[[], float]
    run: Runner

    def get[T](self, path: str, kind: type[T]) -> T:
        """Request one path below the project. Only the fields that `kind` names are read."""
        endpoint = f"projects/{quote(self.target.project, safe='')}/{path}"
        timeout = self.stop - self.clock()
        try:
            if timeout <= 0:
                raise subprocess.TimeoutExpired("glab", timeout)
            reply = self.run(["api", "--hostname", self.target.host, endpoint], timeout)
            if reply.returncode:
                raise _Unread("GitLab request failed. Check the connection, project and sign-in.")
            if len(reply.stdout) > _LIMIT:
                raise _Unread("GitLab sent too much data.")
            return msgspec.json.decode(reply.stdout, type=kind)
        except subprocess.TimeoutExpired:
            raise _Unread("GitLab did not answer in time.") from None
        except FileNotFoundError:
            raise _Unread("glab is missing.") from None
        except OSError:
            raise _Unread("Cannot run glab.") from None
        except ValueError:
            raise _Unread("GitLab sent an unexpected answer.") from None


def _links(texts: list[str], commits: list[str | None]) -> tuple[tuple[str, ...], str]:
    """Whole ticket keys and commits in the shipped work, or none when some of it was undone."""
    text = "\n".join(map(clean, texts))
    if _UNDONE.search(text):
        return (), "GitLab mentions reverted or unfinished work."
    keys = [key for key in _KEY.findall(text) if ID.fullmatch(key)]
    found = dict.fromkeys([*(c for c in commits if c and _COMMIT.fullmatch(c)), *keys])
    if len(found) > _LINKS:
        return (), "GitLab lists too many changes to check."
    return tuple(found), "" if found else "GitLab links no ticket or commit."


class _Version(msgspec.Struct, frozen=True):
    revision: str
    links: tuple[str, ...]
    note: str


def _deployed(project: _Project) -> _Version:
    target = project.target
    query = f"environment={quote(target.environment, safe='')}&status=success"
    path = f"deployments?{query}&order_by=finished_at&sort=desc&per_page=5"
    for row in project.get(path, list[_Deployed]):
        if row.status == "success" and row.environment.name == target.environment:
            break
    else:
        raise _Unread("No successful deployment found.")
    job = row.deployable or _Job()
    revision = _usable(row.ref) if job.tag else ""
    if not revision and not _COMMIT.fullmatch(row.sha):
        raise _Unread("GitLab named no usable version.")
    path = f"deployments/{row.id}/merge_requests?per_page={_MERGES}"
    try:
        merges = project.get(path, list[_Merge])
        if len(merges) >= _MERGES:
            raise _Unread("GitLab lists too many changes to check.")
    except _Unread as exc:
        return _Version(revision or row.sha, (), str(exc))
    shipped = [m for m in merges if m.state == "merged"]
    texts = [job.commit.title if job.commit else "", *(f"{m.title}\n{m.source_branch}" for m in shipped)]
    commits = [row.sha, *(m.merge_commit_sha or m.squash_commit_sha or m.sha for m in shipped)]
    return _Version(revision or row.sha, *_links(texts, commits))


def _shipped_notes(description: str) -> str:
    """Ignore hidden and struck text, and unchecked tasks with their indented children."""
    notes = re.sub(r"<!--.*?(?:-->|\Z)", " ", clean(description), flags=re.S)
    visible = []
    unchecked = None
    for line in re.sub(r"~~.*?~~", " ", notes, flags=re.S).splitlines():
        item = line.lstrip(" \t>")
        indent = len(line) - len(item)
        if not item or (unchecked is not None and indent > unchecked):
            continue
        if _UNCHECKED.match(item):
            unchecked = indent
        else:
            unchecked = None
            visible.append(line)
    return "\n".join(visible)


def _released(project: _Project) -> _Version:
    search = "releases?order_by=released_at&sort=desc&per_page=20"
    for page in range(1, 6):
        rows = project.get(f"{search}&page={page}", list[_Release])
        for row in rows:
            if row.tag_name.startswith(project.target.release_prefix) and _published(
                row, project.observed_ms
            ):
                if not (revision := _usable(row.tag_name)):
                    raise _Unread("GitLab named no usable version.")
                commit = row.commit or _ReleaseCommit()
                texts = [row.name or "", _shipped_notes(row.description or ""), commit.title]
                return _Version(revision, *_links(texts, [commit.id]))
        if len(rows) < 20:
            raise _Unread("No matching release found.")
    raise _Unread("No matching release in the 100 newest releases.")


def _published(release: _Release, observed_ms: int) -> bool:
    date = release.released_at
    return not release.upcoming_release and (
        date is None or date.tzinfo is not None and date <= datetime.fromtimestamp(observed_ms / 1000, UTC)
    )


def _usable(tag: str) -> str:
    return tag if known_revision(tag) and mask(tag) == tag else ""


def fetch_versions(
    cfg: WorkspaceConfig,
    *,
    run: Runner = _glab,
    clock: Callable[[], float] = time.monotonic,
    now_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
) -> DeploymentHistory:
    """Read each configured component once. One that fails leaves a reason and time for the rest."""
    end = clock() + cfg.gitlab.timeout_seconds
    components, unrecorded, notes = [], dict[str, str](), dict[str, str]()
    for index, target in enumerate(cfg.gitlab.components):
        at = clock()
        stop = at + (end - at) / (len(cfg.gitlab.components) - index)
        read = _deployed if target.environment else _released
        observed = now_ms()
        try:
            found = read(_Project(target, stop, observed, clock, run))
        except _Unread as exc:
            unrecorded[target.id] = str(exc)
            continue
        if found.note:
            notes[target.id] = found.note
        base = cfg.app.base_url
        components.append(Deployment("history", observed, base, target.id, found.revision, "", found.links))
    return DeploymentHistory(tuple(components), unrecorded, notes)
