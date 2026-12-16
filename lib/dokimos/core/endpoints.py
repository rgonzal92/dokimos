"""Match only plain controller parameters and the common version segment."""

import re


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
