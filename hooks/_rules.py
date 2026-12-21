"""Isolated command checks loaded only from the plugin hook directory."""

import os
import re
import tomllib
from collections.abc import Iterator
from contextlib import suppress

__all__ = ["approval", "commands", "external", "protected"]


def protected(raw: str) -> bool:
    home = os.path.expanduser("~")
    path = raw.removesuffix("*").replace("${HOME}", home).replace("$HOME", home)
    path = os.path.normpath(os.path.expanduser(path))
    if path.startswith("//"):
        path = "/" + path.lstrip("/")
    roots = "/ .. /home /etc /usr /boot /root /bin /lib /sbin /dev /var /sys /proc /opt /run /lib64".split()
    return path in roots or path in (home, home + "/.claude", home + "/.codex")


def approval(paths: list[str]) -> str:
    for path in paths:
        if re.search(r"\.dokimos/[./]*config\.toml\b", path):
            return "Verify the exact Dokimos settings and approvals."
        if re.search(r"\.allow\b", path):
            name = re.search(r"\b(counted|jira|knowledge|effects)\.allow\b", path)
            grant = name[1] if name else "personal"
            return f"Confirm the exact {grant} approval change."
    return ""


def external(rest: str) -> bool:
    verb = r"(-X|--(request|method)[ =])?\s*(?i:POST|PATCH|PUT|DELETE)\b"
    write = rf"(^| )({verb}|-[dFT]|--(data|json|post-|form|upload-file))"
    if not re.search(write, rest):
        return False
    hosts = {"localhost", "127.0.0.1"}
    with suppress(OSError, ValueError, KeyError, TypeError), open(".dokimos/config.toml", "rb") as fh:
        if isinstance(allowed := tomllib.load(fh)["app"]["allowed_hosts"], list):
            hosts.update(h.lower() for h in allowed if isinstance(h, str))
    urls = re.findall(r"https?://([^/?#\s]+)", rest.lower())
    return not urls or any("@" in h or h not in hosts and h.split(":")[0] not in hosts for h in urls)


def commands(text: str) -> Iterator[list[str]]:
    command = re.sub(r"""(?ms)<<-?\s*(['"]?)(\w+)\1[ \t]*\n.*?^\t*\2$""", "", text)
    parts = re.findall(r"""(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^;&|\s'"])+|[;&|\n]+""", command)
    args: list[str] = []
    for token in [*parts, ";"]:
        if token[0] not in ";&|\n" and (args or not re.match(r"^(sudo|env|command|exec|--)$|^\w+=", token)):
            args.append(token)
        if token[0] not in ";&|\n" or not args:
            continue
        yield args
        args = []
