"""Workspace settings. Relative repository paths start beside .dokimos/."""

import os
import re
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import SplitResult, urlsplit

import msgspec

from dokimos.core import SettingsError
from dokimos.core.files import read_regular, regular_file, safe_file
from dokimos.core.revisions import safe_revision
from dokimos.core.sanitize import evidence_text

_SIGN_IN_PATH = re.compile(r"/(?:log[-_]?out|sign[-_]?out|login|sign[-_]?in)(?:/|$)", re.I)
_ROUTE_PATH = re.compile(r"/[^?#\s]*")
_APP_REVISION = "Set app.revision to a known, non-sensitive application revision ID"
_HOST_CONFLICT = "Keep auth_hosts separate from base_url and allowed_hosts"


class InvalidApplicationRevision(SettingsError):
    pass


def _target(url: str) -> SplitResult | None:
    if "\\" in url or any(ord(ch) <= 32 for ch in url):
        return None
    try:
        target = urlsplit(url)
        if target.scheme not in ("http", "https") or not target.hostname or "@" in target.netloc:
            return None
        return None if target.netloc.endswith(":") or target.port == 0 else target
    except ValueError:
        return None


def _port(url: SplitResult) -> int | None:
    return url.port or {"http": 80, "https": 443}.get(url.scheme)


def _matches(target: SplitResult, hosts: tuple[str, ...]) -> bool:
    port = _port(target)
    for host in hosts:
        rule = urlsplit("//" + host)
        if rule.hostname == target.hostname and (port is None or rule.port in (None, port)):
            return True
    return False


class App(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    base_url: str
    allowed_hosts: tuple[str, ...] = ()
    auth_hosts: tuple[str, ...] = ()
    ignore_noise: tuple[str, ...] = ()
    graphql_paths: tuple[str, ...] = ()
    revision: str = ""

    def __post_init__(self) -> None:
        if self.revision and not safe_revision(self.revision):
            raise ValueError(_APP_REVISION)
        if any(not _ROUTE_PATH.fullmatch(path) for path in self.graphql_paths):
            raise ValueError("Expected a GraphQL path")
        for address in (self.base_url, *self.allowed_hosts, *self.auth_hosts):
            if re.search(r"[\s\\@?#]", address):
                raise ValueError("Invalid application address")
        if _target(self.base_url) is None:
            raise ValueError("Expected an HTTP or HTTPS base URL")
        for host in (*self.allowed_hosts, *self.auth_hosts):
            parts = urlsplit("//" + host)
            if not parts.hostname or parts.path or parts.port == 0 or host.endswith(":"):
                raise ValueError("Expected a hostname with an optional port")

        if self.signing_in(self.base_url) or any(
            _matches(urlsplit("//" + host), self.auth_hosts) for host in self.allowed_hosts
        ):
            raise ValueError(_HOST_CONFLICT)

    def signing_in(self, url: str) -> bool:
        target = _target(url)
        return target is not None and _matches(target, self.auth_hosts)

    def _allowed(self, target: SplitResult, base_only: bool) -> bool:
        base = urlsplit(self.base_url)
        same = (
            target.scheme == base.scheme and target.hostname == base.hostname and _port(target) == _port(base)
        )
        return not _matches(target, self.auth_hosts) and (
            same or not base_only and _matches(target, self.allowed_hosts)
        )

    def allowed(self, url: str, *, base_only: bool = False) -> bool:
        target = _target(url)
        return target is not None and self._allowed(target, base_only)

    def sign_in_url(self, url: str) -> bool:
        target = _target(url)
        return target is not None and (
            _matches(target, self.auth_hosts)
            or bool(_SIGN_IN_PATH.search(target.path) and self._allowed(target, False))
        )


class Viewport(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    width: Annotated[int, msgspec.Meta(gt=0)] = 1280
    height: Annotated[int, msgspec.Meta(gt=0)] = 720


class Browser(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    channel: Literal["chrome", "msedge"] = "chrome"
    executable_path: str | None = None
    headless: bool = True
    viewport: Viewport = Viewport()
    shared: bool = False
    settle_timeout_seconds: Annotated[int, msgspec.Meta(ge=2, le=10)] = 2
    wait_timeout_seconds: Annotated[int, msgspec.Meta(ge=4, le=15)] = 4
    keep_raw_console: bool = False


JIRA_FIELD = re.compile(r"customfield_[0-9]+")
_JIRA_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
JIRA_SITE = re.compile(rf"https://{_JIRA_LABEL}(?:\.{_JIRA_LABEL})+")


class Jira(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    project_key: str = ""
    acceptance_criteria_field: str = ""
    ticket_timeout_seconds: Annotated[int, msgspec.Meta(ge=1, le=300)] = 90
    auth_timeout_seconds: Annotated[int, msgspec.Meta(ge=1, le=30)] = 5
    trusted_criteria_site: str = ""
    trusted_criteria: tuple[str, ...] = ()
    strict_confirmation: bool = False

    def __post_init__(self) -> None:
        if not (self.trusted_criteria or self.trusted_criteria_site):
            return
        sources = {"section"}
        if JIRA_FIELD.fullmatch(self.acceptance_criteria_field):
            sources.add(self.acceptance_criteria_field)
        if not (
            len(self.trusted_criteria_site) <= 261
            and JIRA_SITE.fullmatch(self.trusted_criteria_site)
            and re.fullmatch(r"[A-Z][A-Z0-9_]*", self.project_key)
            and self.trusted_criteria
            and set(self.trusted_criteria) <= sources
        ):
            raise SettingsError(
                "Confirm the Jira HTTPS site, project and criteria sources in /dokimos:setup."
            )


class GitLabComponent(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """One read-only target. Its sign-in stays in glab's own settings (ADR-0019)."""

    id: str
    host: str
    project: str
    environment: str = ""
    release_prefix: str = ""

    def __post_init__(self) -> None:
        track = self.environment or self.release_prefix
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", self.id)
            or self.id.lower() in ("unknown", "pending", "unverified")
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}(?::[0-9]{1,5})?", self.host)
            or not re.fullmatch(r"\w[\w.-]*(?:/\w[\w.-]*)+", self.project, re.ASCII)
            or bool(self.environment) == bool(self.release_prefix)
            or track != track.strip()
            or not track.isprintable()
            or len(track) > 255
        ):
            raise ValueError("Expected an ID, host, project and one environment or release prefix")


class GitLab(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    components: tuple[GitLabComponent, ...] = ()
    timeout_seconds: Annotated[int, msgspec.Meta(ge=1, le=60)] = 20

    def __post_init__(self) -> None:
        if len({c.id for c in self.components}) != len(self.components) or len(self.components) > 8:
            raise ValueError("Expected unique component IDs (at most 8)")


class Repo(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    id: str
    root: str
    role: Literal["frontend", "backend", "tests"]


class SourceLine(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """A reviewed line in configured frontend source. No fuzzy matches or paths outside a source."""

    file: str
    line: int
    text: str

    def __post_init__(self) -> None:
        if any(len(v) > 2000 or not v.isprintable() or evidence_text(v) != v for v in (self.file, self.text)):
            raise SettingsError("Use one short, non-sensitive source line and file name.")

    def current(self, repos: tuple[Repo, ...], check: Callable[[str], bool] | None = None) -> bool | None:
        """Return None when the citation is ineligible for a file read."""
        key, _, path = self.file.partition(":")
        if (
            not re.fullmatch(r"(?:[\w-]+/)*[\w-][\w.-]*\.[jt]sx?", path)
            or re.search("secret|credential|password|token|private|keyfile|auth|environment", path, re.I)
            or not 0 < self.line <= 100_000
            or not self.text.strip()
            or self.text.startswith(("//", "/*", "*"))
        ):
            return None
        root = next((repo.root for repo in repos if repo.id == key and repo.role == "frontend"), None)
        if root is None:
            return None
        try:
            data = read_regular(Path(root).expanduser() / path, limit=1024 * 1024, private=False)
            source = data.decode()
            matches = " ".join(source.splitlines()[self.line - 1].split()) == self.text
            return matches and (check is None or check(source))
        except (IndexError, OSError, ValueError):
            return False


class CountedControl(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    route: str
    intent: str

    def __post_init__(self) -> None:
        if not _ROUTE_PATH.fullmatch(self.route) or not self.intent.strip():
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
            not _ROUTE_PATH.fullmatch(self.route)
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
    discovery_lookups: Annotated[int, msgspec.Meta(ge=1, le=50)] = 15
    discovery_excerpts: Annotated[int, msgspec.Meta(ge=1, le=30)] = 10
    discovery_excerpt_lines: Annotated[int, msgspec.Meta(ge=10, le=500)] = 200

    def __post_init__(self) -> None:
        if len(self.permission_helpers) > 16 or any(
            not re.fullmatch(r"[a-zA-Z_$][a-zA-Z0-9_$*]{0,63}", p) or p.count("*") > 1
            for p in self.permission_helpers
        ):
            raise ValueError("Expected up to 16 helper names with at most one wildcard each.")

    def changed_limits(self) -> str:
        """List the discovery limits that differ from their defaults, for planning skills to follow."""
        limits = (
            ("discovery_lookups", self.discovery_lookups, 15),
            ("discovery_excerpts", self.discovery_excerpts, 10),
            ("discovery_excerpt_lines", self.discovery_excerpt_lines, 200),
        )
        return "".join(f" {name}={value}" for name, value, default in limits if value != default)


def _validate_knowledge(knowledge: tuple[KnowledgeInput, ...]) -> None:
    if len({k.id for k in knowledge}) != len(knowledge) or len(knowledge) > 200:
        raise ValueError("Expected unique knowledge IDs (at most 200)")
    for item in knowledge:
        if (
            not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,47}", item.id)
            or not re.fullmatch(r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+[.]json", item.file)
            or re.search("secret|credential|password|token|private|keyfile|auth|environment", item.file, re.I)
        ):
            raise ValueError("Invalid knowledge input")


class WorkspaceConfig(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    app: App
    browser: Browser = Browser()
    jira: Jira = Jira()
    gitlab: GitLab = GitLab()
    repos: tuple[Repo, ...] = ()
    knowledge: tuple[KnowledgeInput, ...] = ()
    counted_controls: tuple[CountedControl, ...] = ()
    field_state: FieldRule | None = None
    standing_approval: StandingApproval | None = None
    map: MapSettings = MapSettings()

    def __post_init__(self) -> None:
        _validate_knowledge(self.knowledge)
        repo_ids = {r.id for r in self.repos}
        if any(item.repo not in repo_ids for item in self.knowledge):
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
    if str(error) == f"{_APP_REVISION} - at `$.app`" or str(error).endswith(" - at `$.app.revision`"):
        return _APP_REVISION + " in .dokimos/config.toml."
    fields = {f"map.{f.name}": f for f in msgspec.structs.fields(MapSettings)}
    fields |= {f"browser.{f.name}": f for f in msgspec.structs.fields(Browser)}
    for path, field in fields.items():
        if str(error).endswith(f" - at `$.{path}`") and hasattr(field.type, "__metadata__"):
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


def _diagnose(settings: dict[str, object]) -> None:
    hints = []
    if settings.keys() - set(WorkspaceConfig.__struct_fields__):
        hints.append("Check unknown sections or keys in .dokimos/config.toml.")
    if "app" not in settings:
        hints.append("Check settings in app in .dokimos/config.toml.")
    dependencies = {"field_state": "app", "knowledge": "repos"}
    valid: dict[str, object] = {} if "repos" in settings else {"repos": []}
    for field in msgspec.structs.fields(WorkspaceConfig):
        name = field.name
        if name not in settings:
            continue
        dependency = dependencies.get(name)
        try:
            if dependency and dependency not in valid:
                items = msgspec.convert(settings[name], type=field.type)
                if name == "knowledge":
                    _validate_knowledge(items)
                continue
            section = {"app": {"base_url": "https://example.test"}, name: settings[name]}
            if dependency in valid:
                section[dependency] = valid[dependency]
            msgspec.convert(section, type=WorkspaceConfig)
            valid[name] = settings[name]
        except ValueError as exc:
            hints.append(f"{name}: {_setting_hint(exc)}")
    if hints:
        raise SettingsError("\n".join(hints))


def load_config(
    path: Path = Path(".dokimos/config.toml"), *, safe: bool = False, diagnose: bool = False
) -> WorkspaceConfig:
    global _last_config
    with regular_file(path) as fd:
        info = os.fstat(fd)
        if safe and not safe_file(info, private=False):
            raise PermissionError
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
                settings: dict[str, object] = {}
                try:
                    settings = tomllib.loads(data.decode())
                    cfg = msgspec.convert(settings, type=WorkspaceConfig)
                except ValueError as exc:
                    if diagnose and isinstance(exc, msgspec.ValidationError):
                        _diagnose(settings)
                    hint = _setting_hint(exc)
                    error = InvalidApplicationRevision if hint.startswith(_APP_REVISION) else SettingsError
                    raise error(hint) from None
            if key != _signature(os.fstat(fd)):
                raise SettingsError("Settings changed during read. Try again.")
            _last_config = key, cfg
        if cfg.field_state and not safe_file(info):
            raise SettingsError("Field checks require private settings (owner only, mode 0600, no links).")
        return cfg
