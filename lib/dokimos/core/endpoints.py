"""Canonical Page routes and plain controller endpoint template matching."""

import re
from urllib.parse import urlsplit

_ID = re.compile(r"\d+|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


def normalize_route(value: str) -> str:
    url = urlsplit(value)
    parts = [":id" if _ID.fullmatch(p) else p for p in url.path.split("/") if p]
    return "/" + "/".join(parts) + (f"#{url.fragment}" if url.fragment else "")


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
        if part == value or value and re.fullmatch(r"\{\w+\}", part):
            continue
        if re.fullmatch(r"v\{\w+:apiversion\}", part) and re.fullmatch(r"v\d+(?:\.\d+)?", value):
            continue
        return False
    return True
