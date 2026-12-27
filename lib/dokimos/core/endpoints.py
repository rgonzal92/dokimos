"""Canonical Page routes and plain controller endpoint template matching."""

import re
from urllib.parse import urlsplit

OPTIONAL_PARAMETER = re.compile(r"(/:\w+)\?(?=/|$)")
_NAMED = re.compile(r":[a-z_]\w*", re.I)
_RECORD = re.compile(r"\d+|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
_ID = re.compile(rf"{_RECORD.pattern}|{_NAMED.pattern}", re.I)
_PARAM = re.compile(r"\{\w+\}")
_VERSION_PARAM = re.compile(r"v\{\w+:apiversion\}")
_VERSION = re.compile(r"v\d+(?:\.\d+)?")


def _page_path(path: str, ids: re.Pattern[str]) -> str:
    return "/" + "/".join(":id" if ids.fullmatch(p) else p for p in path.split("/") if p)


def declared_page_route(route: str) -> str:
    """Page route for a route declared in source. Only plain named ID parts become :id."""
    # Not a URL: urlsplit would cut :id? at "?". Numbers stay because /step/1 is a fixed route.
    return _page_path(route, _NAMED)


def page_route(page: str) -> str:
    """The Page without the application a citation names first, as in `web:/checkout`."""
    return page and declared_page_route(page if page.startswith("/") else page.partition(":")[2] or page)


def normalize_route(value: str) -> str:
    url = urlsplit(value)
    return _page_path(url.path, _ID) + (f"#{url.fragment}" if url.fragment else "")


def record_id(route: str, path: str) -> str:
    """Read a single concrete record ID from its position on the mapped Page."""
    pattern, parts = route.split("/"), path.split("/")
    if pattern.count(":id") != 1 or len(pattern) != len(parts):
        return ""
    index = pattern.index(":id")
    pattern[index] = record = parts[index]
    return record if pattern == parts and _RECORD.fullmatch(record) else ""


def matches(template: str, path: str) -> bool:
    template = template.partition(" ")[0].casefold()
    path = path.casefold()
    if template == path:
        return True
    if "{" not in template or not path.startswith("/"):
        return False
    parts, values = template.split("/"), path.split("/")
    if len(parts) != len(values):
        return False
    for part, value in zip(parts, values, strict=True):
        if part == value or value and _PARAM.fullmatch(part):
            continue
        if _VERSION_PARAM.fullmatch(part) and _VERSION.fullmatch(value):
            continue
        return False
    return True
