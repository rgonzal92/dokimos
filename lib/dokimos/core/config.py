"""Workspace settings. Relative repository paths start beside .dokimos/."""

import re
import tomllib
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import msgspec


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


class WorkspaceConfig(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    app: App
    browser: Browser = Browser()
    jira: Jira = Jira()
    repos: tuple[Repo, ...] = ()
    counted_controls: tuple[CountedControl, ...] = ()

    def __post_init__(self) -> None:
        if len(set(self.counted_controls)) != len(self.counted_controls):
            raise ValueError("Duplicate counted control")
        if len({repo.id for repo in self.repos}) != len(self.repos):
            raise ValueError("Duplicate repository ID")
        if any(not repo.id.strip() or not repo.root.strip() for repo in self.repos):
            raise ValueError("Missing repository ID or root")


def load_config(path: Path = Path(".dokimos/config.toml")) -> WorkspaceConfig:
    with path.open("rb") as stream:
        return msgspec.convert(tomllib.load(stream), type=WorkspaceConfig)
