"""Workspace settings. Relative repository paths start beside .dokimos/."""

import re
import tomllib
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import msgspec


class App(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    base_url: str
    allowed_hosts: tuple[str, ...] = ()
    auth_hosts: tuple[str, ...] = ()
    ignore_noise: tuple[str, ...] = ()

    def __post_init__(self) -> None:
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


class Repo(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    id: str
    root: str
    role: Literal["frontend", "backend", "tests"]


class WorkspaceConfig(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    app: App
    browser: Browser = Browser()
    jira: Jira = Jira()
    repos: tuple[Repo, ...] = ()

    def __post_init__(self) -> None:
        if len({repo.id for repo in self.repos}) != len(self.repos):
            raise ValueError("Duplicate repository ID")
        if any(not repo.id.strip() or not repo.root.strip() for repo in self.repos):
            raise ValueError("Missing repository ID or root")


def load_config(path: Path = Path(".dokimos/config.toml")) -> WorkspaceConfig:
    with path.open("rb") as stream:
        return msgspec.convert(tomllib.load(stream), type=WorkspaceConfig)
