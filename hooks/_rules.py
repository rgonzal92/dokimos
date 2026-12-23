"""Isolated command checks loaded only from the plugin hook directory."""

import os
import re
import shlex
import stat
import tomllib
from collections.abc import Iterator
from contextlib import suppress

__all__ = ["decide"]

_JIRA = ("deny", "Dokimos only reads Jira. Changes are blocked.")
_READ_ONLY_CMDS = {"cat", "head", "tail", "less", "grep", "rg", "wc", "stat", "ls", "diff", "file"}
_DOKIMOS_MCP = frozenset(
    {
        "mcp__plugin_dokimos_dokimos__browser_snapshot",
        "mcp__plugin_dokimos_dokimos__map_query",
        "mcp__plugin_dokimos_dokimos__browser_act",
        "mcp__plugin_dokimos_dokimos__browser_reset",
    }
)
_SAFE_SUBCOMMANDS = frozenset(
    {"report", "context", "ticket", "find", "trace", "impact", "doctor", "audit", "finding", "plans"}
)
_SAFE_TOKEN = re.compile(r"""(?:'[^']*'|"(?:\\.|[^"\\`$\n\r])*"|\\[^\n\r]|[^;&|\n\r`<>()$\\'"#\s])+|[ \t]+""")
_SOURCE = re.compile(r".+\.(tsx?|jsx?|cs|graphql|gql)")
_PRIVATE_NAME = re.compile(
    r"/\.|secret|credential|passw|token|private|environment|keys?(?![a-z])|key(store|file|chain)"
    r"|(?<![a-z])env(?![a-z])|\.allow(?![a-z])",
    re.I,
)
_MAX_SETTINGS = 1_048_576
WRAPPERS = {
    **dict.fromkeys("command exec -- nohup setsid time if then else elif do while until ! {".split(), ""),
    "sudo": "ugpCDhRTU",
    "env": "uC",
    "timeout": "sk",
    "nice": "n",
    "xargs": "IdaEnLPs",
}


def protected(raw: str) -> bool:
    home = os.path.expanduser("~")
    path = raw.removesuffix("*").replace("${HOME}", home).replace("$HOME", home)
    path = os.path.normpath(os.path.expanduser(path))
    if path.startswith("//"):
        path = "/" + path.lstrip("/")
    roots = "/ .. /home /etc /usr /boot /root /bin /lib /sbin /dev /var /sys /proc /opt /run /lib64".split()
    return path in roots or path in (home, home + "/.claude", home + "/.codex")


def _spellings(path: str, folder: str) -> str:
    """The path as written and where its links lead, one per line."""
    path = os.path.normpath(os.path.join(folder, path))
    with suppress(ValueError):
        return f"{path}\n{os.path.realpath(path)}"
    return path


def approval(paths: list[str], folder: str = "") -> str:
    for raw in paths:
        path = _spellings(raw, folder)
        if re.search(r"\.dokimos/[./]*config\.toml\b", path):
            return "Verify the exact Dokimos settings and approvals."
        if re.search(r"\.allow\b", path):
            name = re.search(r"\b(counted|jira|knowledge|effects)\.allow\b", path)
            grant = name[1] if name else "personal"
            return f"Confirm the exact {grant} approval change."
    return ""


def settings_folder(path: str, folder: str) -> bool:
    return bool(re.search(r"(?m)(^|/)\.dokimos$", _spellings(path, folder)))


def _settings(folder: str) -> dict[str, object]:
    """The Workspace settings, or nothing when they are linked, oversized or unreadable."""
    path = os.path.join(os.path.realpath(folder), ".dokimos", "config.toml")
    with suppress(OSError, ValueError, RecursionError):
        info = os.stat(path)
        if os.path.realpath(path) == path and stat.S_ISREG(info.st_mode) and info.st_size <= _MAX_SETTINGS:
            with open(path, "rb") as fh:
                return tomllib.load(fh)
    return {}


def external(rest: str) -> bool:
    verb = r"(-X|--(request|method)[ =])?\s*(?i:POST|PATCH|PUT|DELETE)\b"
    write = rf"(^| )({verb}|-[dFT]|--(data|json|post-|form|upload-file))"
    if not re.search(write, rest):
        return False
    hosts = {"localhost", "127.0.0.1"}
    app = _settings("").get("app")
    if isinstance(app, dict) and isinstance(allowed := app.get("allowed_hosts"), list):
        hosts.update(h.lower() for h in allowed if isinstance(h, str))
    urls = re.findall(r"https?://([^/?#\s]+)", rest.lower())
    return not urls or any("@" in h or h not in hosts and h.split(":")[0] not in hosts for h in urls)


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


def commands(text: object) -> Iterator[tuple[list[str], str]]:
    """Each command without its wrappers, and the folder an earlier `cd` moved to."""
    if not isinstance(text, str):
        return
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


def _copy_targets(words: list[str]) -> list[str]:
    """Destination candidates for cp/mv/install/rsync/ln, including -t and trailing flags."""
    dests: list[str] = []
    positionals: list[str] = []
    it = iter(words[1:])
    for word in it:
        if word == "--":
            positionals.extend(it)
            break
        if word in {"-t", "--target-directory"}:
            dests.extend(next(it, "").split()[:1])
        elif word.startswith("--target-directory="):
            dests.append(word.partition("=")[2])
        elif word.startswith("-t") and len(word) > 2:
            dests.append(word[2:])
        elif not word.startswith("-"):
            positionals.append(word)
    if positionals:
        dests.append(positionals[-1])
    return dests


def _check_command(args: list[str], here: str, found: list[tuple[str, str]]) -> None:
    words = [t.strip("'\"") for t in args]
    cmd, raw, rest = os.path.basename(words[0]), args[1:], " ".join(words[1:])
    reading = cmd in _READ_ONLY_CMDS or cmd == "sed" and not re.search(r"(^| )(-\w*i|--in-place)", rest)
    copy_dests = _copy_targets(words) if cmd in {"cp", "mv", "install", "rsync", "ln"} else []
    write_targets = [] if reading else copy_dests if cmd in {"cp", "install", "rsync"} else words[1:]
    targets = [*write_targets, *re.findall(r"(?:>>?\|?|(?<![a-zA-Z])[wW])\s*(\S+)", " ".join(words))]
    folder = any(settings_folder(dest, here) for dest in copy_dests)
    grant = approval(targets, here)
    if folder or grant:
        found.insert(0, ("ask", "Verify the settings folder." if folder else grant))
    if cmd == "acli" and rest != "version" and not ({"-h", "--help", "--version"} & set(raw)):
        read = r"jira (workitem (view|search|(comment|link|attachment) list)|project (view|list))"
        if not re.match(rf"({read}|(jira )?auth status)( |$)", rest):
            found.append(_JIRA)
    if cmd == "rm" and re.search(r"(^| )-(\w*[rfR]|-recursive|-force)", rest):
        if any(map(protected, words[1:])):
            found.append(("deny", "Removing a protected folder is blocked."))
    if cmd == "git" and re.search(r"(^| )(push .*?(-f\b|--force)|clean .*?-\w*f|reset .*?--hard)", rest):
        found.append(("ask", "Confirm this destructive Git command."))
    if cmd in {"psql", "sqlite3", "mysql", "sqlcmd", "echo"} and re.search(
        r"\b(drop\s+(database|table)|truncate)\b", rest, re.I
    ):
        found.append(("ask", "Confirm this destructive SQL statement."))
    if cmd in {"curl", "wget", "xh"} and external(rest):
        found.append(("ask", "Confirm this HTTP write to an unlisted or unclear host."))


def _has_shell_meta(command: str) -> bool:
    pos = 0
    for match in _SAFE_TOKEN.finditer(command):
        if match.start() != pos:
            return True
        pos = match.end()
    return pos != len(command)


def _safe_dokimos(command: object, plugin_root: str, cwd: str) -> bool:
    if not isinstance(command, str) or not command.strip() or _has_shell_meta(command):
        return False
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    if len(argv) < 4:
        return False
    launcher, data_dir, project_dir, sub = argv[0], argv[1], argv[2], argv[3]
    rest = argv[4:]
    expected = os.path.join(os.path.realpath(plugin_root), "scripts", "dokimos")
    real_cwd = os.path.realpath(cwd)
    if (
        not os.path.isabs(launcher)
        or os.path.realpath(launcher) != expected
        or not os.path.isabs(project_dir)
        or os.path.realpath(project_dir) != real_cwd
        or not os.path.isabs(data_dir)
    ):
        return False
    real_data = os.path.realpath(data_dir)
    if real_data == real_cwd or real_data.startswith(real_cwd.rstrip(os.sep) + os.sep):
        return False
    return (
        sub in _SAFE_SUBCOMMANDS
        or sub == "map"
        and rest[:1] in (["sync"], ["unresolved"])
        or sub == "auth"
        and rest in (["status"], ["status", "--live"])
    )


def _plain_file(path: str, root: str) -> bool:
    """Whether this names a regular file below the root, with no link, `..` or second name on the way."""
    rest = path.removeprefix(root)
    if rest == path or not rest.startswith("/") or _PRIVATE_NAME.search(rest):
        return False
    info = os.lstat(path)
    direct = os.path.realpath(path) == os.path.realpath(root) + rest
    return direct and stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _source_roots(cwd: str) -> Iterator[str]:
    """Configured source folders. Skip links, system folders and any folder that holds the home folder."""
    home = os.path.realpath(os.path.expanduser("~")).lower() + "/"
    repos = _settings(cwd).get("repos")
    for repo in repos if isinstance(repos, list) else []:
        raw = repo.get("root") if isinstance(repo, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            continue
        root = os.path.normpath(os.path.join(os.path.realpath(cwd), raw))
        if root == os.path.realpath(root) and not protected(root) and not home.startswith(root.lower() + "/"):
            yield root


def _safe_read(path: object, plugin_root: str, cwd: str) -> bool:
    if not isinstance(path, str):
        return False
    with suppress(OSError, ValueError):
        if path.endswith(".md"):
            return any(_plain_file(path, os.path.join(plugin_root, name)) for name in ("skills", "docs"))
        if _SOURCE.fullmatch(path) and not _PRIVATE_NAME.search(path):
            return any(_plain_file(path, root) for root in _source_roots(cwd))
    return False


def _tier_one_two(tool: str, tool_input: dict[str, object]) -> tuple[str, str] | None:
    found: list[tuple[str, str]] = []
    if re.match(r"mcp__.*(jira|atlassian)", tool, re.I):
        if not re.match(r"^(get|search|list)(?:_|[A-Z]|$)", tool.split("__")[-1]):
            found.append(_JIRA)
    if tool in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:  # Only the user widens a Standing Approval.
        path = str(tool_input.get("file_path") or tool_input.get("notebook_path"))
        if grant := approval([path]):
            found.append(("ask", grant))
    if tool == "Bash":
        for args, here in commands(tool_input.get("command", "")):
            _check_command(args, here, found)
    return max(found, key=lambda item: item[0] == "deny") if found else None


def decide(event: object, plugin_root: str, cwd: str) -> tuple[str, str] | None:
    if not isinstance(event, dict) or not isinstance(tool := event.get("tool_name", ""), str):
        return None
    tool_input = event["tool_input"] if tool and isinstance(event.get("tool_input"), dict) else {}
    if blocked := _tier_one_two(tool, tool_input):
        return blocked
    if tool in _DOKIMOS_MCP:
        return ("allow", "Dokimos MCP tool.")
    if tool == "Bash" and _safe_dokimos(tool_input.get("command", ""), plugin_root, cwd):
        return ("allow", "Safe Dokimos launcher command.")
    if tool == "Read" and _safe_read(tool_input.get("file_path"), plugin_root, cwd):
        return ("allow", "Dokimos guide or configured source file.")
    return None
