"""Workspace settings. Relative repository paths start beside .dokimos/."""

import os
import re
import tomllib
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import msgspec

from dokimos.core import SettingsError
from dokimos.core.files import regular_file, safe_file

_SIGN_IN_PATH = re.compile(r"/(?:log[-_]?out|sign[-_]?out|login|sign[-_]?in)(?:/|$)", re.I)
_HOST_CONFLICT = "Keep auth_hosts separate from base_url and allowed_hosts"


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

        base = url.netloc if url.port else url.netloc + (":443" if url.scheme == "https" else ":80")
        if any(_matches("//" + host, self.auth_hosts) for host in (base, *self.allowed_hosts)) or any(
            _matches("//" + host, self.allowed_hosts) for host in self.auth_hosts
        ):
            raise ValueError(_HOST_CONFLICT)

    def signing_in(self, url: str) -> bool:
        return _matches(url, self.auth_hosts)

    def allowed(self, url: str, *, base_only: bool = False) -> bool:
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
            return not self.signing_in(url) and (same or not base_only and _matches(url, self.allowed_hosts))
        except ValueError:
            return False

    def sign_in_url(self, url: str) -> bool:
        return self.signing_in(url) or (self.allowed(url) and bool(_SIGN_IN_PATH.search(urlsplit(url).path)))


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


class StandingApproval(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """Live Effects allowed in advance for one staging Agency. Shared mode ignores it (ADR-0005)."""

    agency: str
    allow: tuple[Literal["save", "create", "edit"], ...]
    role: str = ""

    def __post_init__(self) -> None:
        names = (self.agency, *([self.role] if self.role else ()))
        if any(not name.strip() or not name.isprintable() for name in names):
            raise ValueError("Expected an Agency and optional role")
        if not self.allow or len(set(self.allow)) != len(self.allow):
            raise ValueError("Expected unique allowed kinds")


class KnowledgeInput(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    id: str
    repo: str
    file: str
    purpose: Literal["setting", "contract", "requirement", "observation", "link"]
    revision: Literal[1]
    source_repo: str = ""


class MapSettings(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    permission_helpers: tuple[str, ...] = ()
    discovery_lookups: Annotated[int, msgspec.Meta(ge=1, le=20)] = 5
    discovery_excerpts: Annotated[int, msgspec.Meta(ge=1, le=10)] = 3
    discovery_excerpt_lines: Annotated[int, msgspec.Meta(ge=10, le=120)] = 40

    def __post_init__(self) -> None:
        if len(self.permission_helpers) > 16 or any(
            not re.fullmatch(r"[a-zA-Z_$][a-zA-Z0-9_$*]{0,63}", p) or p.count("*") > 1
            for p in self.permission_helpers
        ):
            raise ValueError("Expected up to 16 helper names with at most one wildcard each.")

    def changed_limits(self) -> str:
        """List the discovery limits that differ from their defaults, for planning skills to follow."""
        limits = {
            "discovery_lookups": self.discovery_lookups,
            "discovery_excerpts": self.discovery_excerpts,
            "discovery_excerpt_lines": self.discovery_excerpt_lines,
        }
        defaults = {f.name: f.default for f in msgspec.structs.fields(self)}
        return "".join(f" {name}={n}" for name, n in limits.items() if n != defaults[name])


class WorkspaceConfig(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    app: App
    browser: Browser = Browser()
    jira: Jira = Jira()
    repos: tuple[Repo, ...] = ()
    knowledge: tuple[KnowledgeInput, ...] = ()
    counted_controls: tuple[CountedControl, ...] = ()
    field_state: FieldRule | None = None
    standing_approval: StandingApproval | None = None
    map: MapSettings = MapSettings()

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


def _setting_hint(error: ValueError) -> str:
    # Show only a known section or our own fixed text, never a TOML fragment or an unknown key.
    match = re.search(r" - at `\$\.([a-z_]+)(?:[.\[`])", str(error))
    section = match[1] if match and match[1] in WorkspaceConfig.__struct_fields__ else ""
    if str(error).startswith("Duplicate repository ID"):
        return "Duplicate repository ID. Choose unique IDs in .dokimos/config.toml."
    for field in msgspec.structs.fields(MapSettings):
        if field.name.startswith("discovery_") and str(error).endswith(f" - at `$.map.{field.name}`"):
            (limit,) = field.type.__metadata__
            return (
                f"Set {field.name} to a whole number from {limit.ge} to {limit.le} in .dokimos/config.toml."
            )
    problem = f"Check settings in {section}" if section else "Check settings"
    if str(error) == f"{_HOST_CONFLICT} - at `$.app`":
        problem = _HOST_CONFLICT
    return f"{problem} in .dokimos/config.toml. Compare with the example in /dokimos:setup."


_MAX_SETTINGS = 1_048_576
_last_config: tuple[tuple[int, ...], WorkspaceConfig] | None = None


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_mode)


def load_config(path: Path = Path(".dokimos/config.toml")) -> WorkspaceConfig:
    global _last_config
    with regular_file(path) as fd:
        info = os.fstat(fd)
        key, cached = _signature(info), _last_config
        if cached and cached[0] == key:
            cfg = cached[1]
        else:
            with os.fdopen(fd, "rb", closefd=False) as stream:
                if (
                    info.st_size > _MAX_SETTINGS
                    or len(data := stream.read(_MAX_SETTINGS + 1)) > _MAX_SETTINGS
                ):
                    raise SettingsError("Settings file too large. Keep .dokimos/config.toml within 1 MiB.")
                try:
                    cfg = msgspec.convert(tomllib.loads(data.decode()), type=WorkspaceConfig)
                except ValueError as exc:
                    raise SettingsError(_setting_hint(exc)) from None
            if key != _signature(os.fstat(fd)):
                raise SettingsError("Settings changed during read. Try again.")
            _last_config = key, cfg
        if cfg.field_state and not safe_file(info):
            raise SettingsError("Field checks require private settings (owner only, mode 0600, no links).")
        return cfg
