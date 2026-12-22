"""Isolated command checks loaded only from the plugin hook directory."""

import os
import re
import tomllib
from collections.abc import Iterator
from contextlib import suppress

__all__ = ["approval", "commands", "external", "protected", "settings_folder"]


def protected(raw: str) -> bool:
    home = os.path.expanduser("~")
    path = raw.removesuffix("*").replace("${HOME}", home).replace("$HOME", home)
    path = os.path.normpath(os.path.expanduser(path))
    if path.startswith("//"):
        path = "/" + path.lstrip("/")
    roots = "/ .. /home /etc /usr /boot /root /bin /lib /sbin /dev /var /sys /proc /opt /run /lib64".split()
    return path in roots or path in (home, home + "/.claude", home + "/.codex")


def approval(paths: list[str], folder: str = "") -> str:
    for path in paths:
        if folder:
            path = os.path.normpath(os.path.join(folder, path))
        if re.search(r"\.dokimos/[./]*config\.toml\b", path):
            return "Verify the exact Dokimos settings and approvals."
        if re.search(r"\.allow\b", path):
            name = re.search(r"\b(counted|jira|knowledge|effects)\.allow\b", path)
            grant = name[1] if name else "personal"
            return f"Confirm the exact {grant} approval change."
    return ""


def settings_folder(path: str, folder: str) -> bool:
    return bool(re.search(r"(^|/)\.dokimos(/\.?)*$", os.path.join(folder, path)))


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


WRAPPERS = {
    **dict.fromkeys("command exec -- nohup setsid time if then else elif do while until ! {".split(), ""),
    "sudo": "ugpCDhRTU",
    "env": "uC",
    "timeout": "sk",
    "nice": "n",
    "xargs": "IdaEnLPs",
}


def _unwrap(args: list[str]) -> list[str]:
    """Drop words that only run the command after them, and their options with separate values."""
    args = args.copy()
    if args and args[-1].count(")") > args[-1].count("("):
        args[-1] = args[-1].rstrip(")")
    wrapper = ""
    while args:
        opened = re.match(r"(?:\w+=)?(?:\$?\(|`)+", args[0])
        if opened:
            args[0] = args[0][opened.end() :]
        name = os.path.basename(args[0])
        if name in WRAPPERS:
            wrapper = name
        elif WRAPPERS.get(wrapper) and re.fullmatch(r"-.+", args[0]):
            if len(args[0]) == 2 and args[0][1] in WRAPPERS[wrapper]:
                del args[:1]
        elif (
            args[0]
            and not re.match(r"\w+=", args[0])
            and not (wrapper == "timeout" and re.fullmatch(r"[\d.]+[smhd]?", args[0]))
        ):
            break
        del args[:1]
    return args


def commands(text: str) -> Iterator[tuple[list[str], str]]:
    """Each command without its wrappers, and the folder an earlier `cd` moved to."""
    folder = ""
    command = re.sub(r"""(?ms)<<-?\s*(['"]?)(\w+)\1[ \t]*\n.*?^\t*\2$""", "", text)
    parts = re.findall(r"""(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^;&|\s'"])+|[;&|\n]+""", command)
    args: list[str] = []
    for token in [*parts, ";"]:
        if token[0] not in ";&|\n":
            args.append(token)
            continue
        if args := _unwrap(args):
            yield args, folder
            if args[0] == "cd":
                folder = os.path.join(folder, args[-1].strip("'\"")) if len(args) > 1 else ""
        args = []
