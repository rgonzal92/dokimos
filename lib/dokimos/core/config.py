"""Workspace settings. Relative repository paths start beside .dokimos/."""

import os
import re
import stat
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import msgspec

from dokimos.core import SettingsError


def personal_storage(*, create: bool = False) -> Path:
    home = Path.home()
    root = home / ".local/share/dokimos"
    if not home.is_absolute() or ".." in home.parts or root.is_relative_to(Path.cwd()):
        raise ValueError("Keep private Dokimos data outside the application.")
    for part in reversed(root.parents):
        if create and part.is_relative_to(home) and part != home:
            part.mkdir(mode=0o700, exist_ok=True)
        info = part.lstat()
        sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX and part in home.parents
        unsafe = info.st_mode & 0o022 and not sticky
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()) or unsafe:
            raise ValueError(f"Unsafe private directory component: {part.name}")
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if info.st_uid != os.getuid() or info.st_mode != stat.S_IFDIR | 0o700:
        raise PermissionError(f"Unsafe ownership, type or permissions on {root.name}")
    return root


def _matches(url: str, hosts: tuple[str, ...]) -> bool:
    parsed = urlsplit(url)
    return any(host.lower() in (parsed.hostname, parsed.netloc.lower()) for host in hosts)


class App(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    base_url: str
    allowed_hosts: tuple[str, ...] = ()
    auth_hosts: tuple[str, ...] = ()
    ignore_noise: tuple[str, ...] = ()
    graphql_paths: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if any(not re.fullmatch(r"/[^?#\s]*", path) for path in self.graphql_paths):
            raise ValueError("Expected a GraphQL path")
        for address in (self.base_url, *self.allowed_hosts, *self.auth_hosts):
            if re.search(r"[\s\\@?#]", address):
                raise ValueError("Invalid application address")
        url = urlsplit(self.base_url)
        if url.scheme not in ("http", "https") or not url.hostname or url.port == 0:
            raise ValueError("Expected an HTTP or HTTPS base URL")
        for host in (*self.allowed_hosts, *self.auth_hosts):
            parts = urlsplit("//" + host)
            if not parts.hostname or parts.path or parts.port == 0:
                raise ValueError("Expected a hostname with an optional port")

    def signing_in(self, url: str) -> bool:
        return _matches(url, self.auth_hosts)

    def allowed(self, url: str) -> bool:
        if "\\" in url or any(ord(ch) <= 32 for ch in url):
            return False
        try:
            target, base = urlsplit(url), urlsplit(self.base_url)
            if target.scheme not in ("http", "https") or not target.hostname or "@" in target.netloc:
                return False
            default = 443 if target.scheme == "https" else 80
            same = (
                target.scheme == base.scheme
                and target.hostname == base.hostname
                and (target.port if target.port is not None else default) == (base.port or default)
            )
            return not self.signing_in(url) and (same or _matches(url, self.allowed_hosts))
        except ValueError:
            return False


class Viewport(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    width: Annotated[int, msgspec.Meta(gt=0)] = 1280
    height: Annotated[int, msgspec.Meta(gt=0)] = 720


class Browser(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    channel: Literal["chrome", "msedge"] = "chrome"
    executable_path: str | None = None
    headless: bool = True
    viewport: Viewport = Viewport()
    shared: bool = False


class Jira(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    project_key: str = ""
    acceptance_criteria_field: str = ""
    ticket_timeout_seconds: Annotated[int, msgspec.Meta(ge=1, le=300)] = 90
    auth_timeout_seconds: Annotated[int, msgspec.Meta(ge=1, le=30)] = 5


class Repo(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    id: str
    root: str
    role: Literal["frontend", "backend", "tests"]


class CountedControl(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    route: str
    intent: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"/[^?#\s]*", self.route) or not self.intent.strip():
            raise ValueError("Expected a route and intent")


class FieldRule(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    route: str
    frame_origin: str
    group: str
    row: str
    position: int
    field: str
    error_slot: str | None = None

    def __post_init__(self) -> None:
        origin = urlsplit(self.frame_origin)
        ids = [self.group, self.row, self.field]
        if self.error_slot is not None:
            ids.append(self.error_slot)
        if (
            not re.fullmatch(r"/[^?#\s]*", self.route)
            or self.frame_origin != f"{origin.scheme}://{origin.netloc}"
            or not origin.hostname
            or self.position < 1
            or len(set(ids)) != len(ids)
            or any(not re.fullmatch(r"[\w.:-]{1,128}", name) for name in ids)
        ):
            raise ValueError("Check the field rule and one-based position.")


class KnowledgeInput(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    id: str
    repo: str
    file: str
    purpose: Literal["setting", "contract", "requirement", "observation", "link"]
    revision: Literal[1]
    source_repo: str = ""


class WorkspaceConfig(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    app: App
    browser: Browser = Browser()
    jira: Jira = Jira()
    repos: tuple[Repo, ...] = ()
    knowledge: tuple[KnowledgeInput, ...] = ()
    counted_controls: tuple[CountedControl, ...] = ()
    field_state: FieldRule | None = None

    def __post_init__(self) -> None:
        if len({k.id for k in self.knowledge}) != len(self.knowledge) or len(self.knowledge) > 200:
            raise ValueError("Expected unique knowledge IDs (at most 200)")
        repo_ids = {r.id for r in self.repos}
        for item in self.knowledge:
            if (
                item.repo not in repo_ids
                or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,47}", item.id)
                or not re.fullmatch(r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+[.]json", item.file)
                or re.search(
                    "secret|credential|password|token|private|keyfile|auth|environment", item.file, re.I
                )
            ):
                raise ValueError("Invalid knowledge input")
        if self.field_state and not self.app.allowed(self.field_state.frame_origin):
            raise ValueError("Field origin outside the configured application.")
        if len(set(self.counted_controls)) != len(self.counted_controls):
            raise ValueError("Duplicate counted control")
        if len({repo.id for repo in self.repos}) != len(self.repos):
            raise ValueError("Duplicate repository ID")
        if any(not repo.id.strip() or not repo.root.strip() for repo in self.repos):
            raise ValueError("Missing repository ID or root")


@contextmanager
def regular_file(path: Path) -> Iterator[int]:
    """Resolve each component from its open parent and never follow links."""
    path = path.absolute()
    if ".." in path.parts:
        raise ValueError("Use a direct path.")
    fd = os.open(path.anchor, os.O_DIRECTORY)
    try:
        for i, part in enumerate(path.parts[1:], start=1):
            parent = fd
            flags = os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY
            if i < len(path.parts) - 1:
                flags |= os.O_DIRECTORY
            fd = os.open(part, flags, dir_fd=parent)
            os.close(parent)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Expected a regular file.")
        yield fd
    finally:
        os.close(fd)


def _safe_file(info: os.stat_result, *, private: bool = True, limit: int | None = None) -> bool:
    bad_mode = stat.S_IMODE(info.st_mode) != 0o600 if private else bool(info.st_mode & 0o022)
    return (
        info.st_uid == os.getuid()
        and info.st_nlink == 1
        and not bad_mode
        and (limit is None or info.st_size <= limit)
    )


def read_regular(path: Path, *, limit: int, private: bool = True) -> bytes:
    """Read a bounded regular file after verifying ownership, hard-link count and mode."""
    with regular_file(path) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
        if not _safe_file(os.fstat(fd), private=private, limit=limit):
            raise PermissionError(f"Unsafe ownership, type or permissions on {path.name}")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise PermissionError(f"Oversize {path.name}")
        return data


def read_allowlist(name: str, *, create_dir: bool = False) -> set[str]:
    """Read an owner-only 0600 SHA-256 allowlist under personal_storage()."""
    data = read_regular(personal_storage(create=create_dir) / name, limit=65536)
    lines = data.decode("ascii").splitlines() if data.isascii() else None
    if lines is None or any(not re.fullmatch("[0-9a-f]{64}", line) for line in lines):
        raise ValueError(f"Invalid {name}. Use one SHA-256 per line.")
    return set(lines)


def _setting_hint(error: ValueError) -> str:
    # Show only a known section, never a TOML fragment or an unknown key.
    match = re.search(r" - at `\$\.([a-z_]+)(?:[.\[`])", str(error))
    section = match[1] if match and match[1] in WorkspaceConfig.__struct_fields__ else ""
    if str(error).startswith("Duplicate repository ID"):
        return "Duplicate repository ID. Choose unique IDs in .dokimos/config.toml."
    where = f" in {section}" if section else ""
    return f"Check settings{where} in .dokimos/config.toml. Compare with the example in /dokimos:setup."


def load_config(path: Path = Path(".dokimos/config.toml")) -> WorkspaceConfig:
    with regular_file(path) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
        try:
            cfg = msgspec.convert(tomllib.load(stream), type=WorkspaceConfig)
        except ValueError as exc:
            raise SettingsError(_setting_hint(exc)) from None
        if cfg.field_state and not _safe_file(os.fstat(fd)):
            raise SettingsError("Field checks require private settings (owner only, mode 0600, no links).")
        return cfg
