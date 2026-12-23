"""Tell which address a guard requires, when its condition says so plainly."""

import re
from collections.abc import Iterable

from dokimos.core.endpoints import declared_page_route
from dokimos.core.sanitize import QUOTED

_CURRENT = (
    r"(?:(?:(?:window|router|history|props)\??\.)?(?:location\??\.)?pathname|router\??\.asPath"
    r"|req(?:uest)?\??\.(?:nextUrl\??\.pathname|path|url))"
)
_ROUTE = r"""["'](/[^"']*)["']"""
_PLAIN = re.compile(
    rf"{_CURRENT}\s*===?\s*{_ROUTE}|{_ROUTE}\s*===?\s*{_CURRENT}|{_CURRENT}\??\.startsWith\(\s*{_ROUTE}\s*\)"
)
_ADDRESS = re.compile(r"path|url|route|location|href", re.I)
_TOKEN = re.compile(rf"{QUOTED.pattern}|[()\[\]{{}},]|&&|\|\||\?(?!\.)")
_LONGEST = 2_000


def _split(text: str) -> list[str]:
    """The checks that must all hold: inside one pair of brackets, or on each side of a top-level `&&`.

    A condition that offers an alternative stays whole.
    """
    parts, start, depth, wrapped = list[str](), 0, 0, text.startswith("(")
    for match in _TOKEN.finditer(text):
        mark = match[0]
        if mark in ("(", "[", "{"):
            depth += 1
        elif mark in (")", "]", "}"):
            depth -= 1
            wrapped = wrapped and (depth > 0 or match.end() == len(text))
        elif depth == 0 and mark == "&&":
            parts.append(text[start : match.start()].strip())
            start = match.end()
        elif depth == 0 and mark in ("||", "?", ","):
            return [text]
    if depth:
        return [text]
    return [text[1:-1].strip()] if wrapped else [*parts, text[start:].strip()]


def guarded_routes(condition: str, routes: Iterable[str]) -> set[str]:
    """The routes that a guard's condition names, or none unless it only checks the current address.

    A negated, compared or alternative check can mean every other Page, so it names none.
    """
    checks = list[re.Match[str]]()
    waiting = [condition.strip()] if len(condition) <= _LONGEST else []
    while waiting:
        text = waiting.pop()
        if (parts := _split(text)) != [text]:
            waiting.extend(parts)
        elif plain := _PLAIN.fullmatch(text):
            checks.append(plain)
        elif _ADDRESS.search(QUOTED.sub("", text)):
            return set()
    return {route for route in routes if checks and all(_meets(route, check) for check in checks)}


def _meets(route: str, check: re.Match[str]) -> bool:
    exact = check[1] or check[2]
    return route == declared_page_route(exact) if exact else route.startswith(check[3])
