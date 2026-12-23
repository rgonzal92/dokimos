"""Isolated command checks loaded only from the plugin hook directory."""

import os
import re
import runpy
import shlex
import stat
import tomllib
from collections.abc import Callable, Iterator
from contextlib import suppress
from errno import EINVAL
from functools import cache, partial

__all__ = ["decide"]

_JIRA = ("deny", "Dokimos only reads Jira. Changes are blocked.")
_GITLAB = ("deny", "Dokimos only reads GitLab releases and deployments. Changes and credentials are blocked.")
_GITLAB_ASK = ("ask", "Confirm this GitLab command. Dokimos needs only releases and deployments.")
_RAW_CONSOLE = ("deny", "Raw console logs stay human-only. Inspect console-raw.jsonl outside the agent.")
_GLAB_SECRETS = {"alias", "auth", "config", "securefile", "token", "variable"}
_GLAB_READ = re.compile(
    r"/?projects/[^/?$]+/(deployments|environments|merge_requests|releases|repository/(commits|compare|tags))"
    r"([/?][^$]*)?"
)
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

_MAX_SETTINGS = 65_536
_MAX_FOLDER = 4096
_MAX_WORK = 4_000_000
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


class _TooLong(Exception):
    """A command names more paths than the hook can check in time."""


class _Paths:
    """Read paths as written and where their links lead, within one fixed amount of work."""

    def __init__(self) -> None:
        self.left = _MAX_WORK

    def _spend(self, path: str) -> None:
        self.left -= len(path) + 64
        if self.left < 0:
            raise _TooLong

    def follow(self, path: str) -> str:
        done = "" if path.startswith("/") else os.getcwd().rstrip("/")
        todo = path.split("/")[::-1]
        while todo:
            part = todo.pop()
            if part == "..":
                done = done.rpartition("/")[0]
            elif part not in ("", "."):
                step = f"{done}/{part}"
                self._spend(step)
                try:
                    target = os.readlink(step)
                except (OSError, ValueError) as exc:
                    if isinstance(exc, OSError) and exc.errno == EINVAL:
                        done = step
                        continue
                    rest = os.path.normpath("/".join([step, *todo[::-1]]))
                    if rest == step or rest.startswith(step + "/"):
                        return rest
                    self._spend(rest)
                    done, todo = "", rest.split("/")[::-1]
                    continue
                self._spend(target)
                done = "" if target.startswith("/") else done
                todo.extend(target.split("/")[::-1])
        return done or "/"

    def question(self, check: Callable[[], str]) -> str:
        """The check's question. Ask once when the work runs out, then skip later checks."""
        if self.left < 0:
            return ""
        try:
            return check()
        except _TooLong:
            self.left = -1
            return "This command is too long to check. Confirm it or split it."

    def spellings(self, path: str, folder: str = "") -> str:
        """The path as written and as resolved, one per line."""
        path = os.path.join(folder, path)
        self._spend(path)
        return f"{os.path.normpath(path)}\n{self.follow(path)}"


def approval(paths: list[str], folder: str, work: _Paths) -> str:
    for raw in paths:
        path = work.spellings(raw, folder)
        if re.search(r"\.dokimos/[./]*config\.toml\b", path):
            return "Verify the exact Dokimos settings and approvals."
        if re.search(r"\.allow\b", path):
            name = re.search(r"\b(counted|jira|knowledge|effects|console)\.allow\b", path)
            grant = name[1] if name else "personal"
            return f"Confirm the exact {grant} approval change."
    return ""


@cache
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
            if args[0] == "cd" and len(folder) <= _MAX_FOLDER:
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


def _changed_settings(args: list[str], here: str, work: _Paths) -> str:
    """Why a command that can change the settings or an approval needs a question."""
    if len(here) > _MAX_FOLDER:
        raise _TooLong
    words = [t.strip("'\"") for t in args]
    cmd, rest = os.path.basename(words[0]), " ".join(words[1:])
    reading = cmd in _READ_ONLY_CMDS or cmd == "sed" and not re.search(r"(^| )(-\w*i|--in-place)", rest)
    copy_dests = _copy_targets(words) if cmd in {"cp", "mv", "install", "rsync", "ln"} else []
    write_targets = [] if reading else copy_dests if cmd in {"cp", "install", "rsync"} else words[1:]
    targets = [*write_targets, *re.findall(r"(?:>>?\|?|(?<![a-zA-Z])[wW])\s*(\S+)", " ".join(words))]
    if any(re.search(r"(?m)(^|/)\.dokimos$", work.spellings(dest, here)) for dest in copy_dests):
        return "Verify the settings folder."
    return approval(targets, here, work)


def _check_command(args: list[str], found: list[tuple[str, str]]) -> None:
    words = [t.strip("'\"") for t in args]
    cmd, raw, rest = os.path.basename(words[0]), args[1:], " ".join(words[1:])
    if cmd == "acli" and rest != "version" and not ({"-h", "--help", "--version"} & set(raw)):
        read = r"jira (workitem (view|search|(comment|link|attachment) list)|project (view|list))"
        if not re.match(rf"({read}|(jira )?auth status)( |$)", rest):
            found.append(_JIRA)
    found.extend(filter(None, map(_glab_verdict, _glab_calls(args))))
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


def _bare(word: str) -> str:
    """One word without its quoting. Spaces and nothing at all stay visible as part of the word."""
    return re.sub(r"\s", "_", re.sub(r"[\"'\\]", "", word)).rstrip(")") or "_"


def _is_glab(word: str) -> bool:
    return os.path.basename(_bare(word)) == "glab"


def _glab_calls(args: list[str]) -> Iterator[list[str]]:
    """The words after each glab in this command, including those in a command substitution."""
    if _is_glab(args[0]):
        yield [_bare(a) for a in args[1:]]
    parts = re.split(r"[$<>]\(|`", " ".join(a for a in args if not re.fullmatch(r"'[^']*'", a)))
    for number, part in enumerate(parts[1:], 2):
        if "glab" not in re.sub(r"[\"'\\]", "", part):
            continue
        cut = number < len(parts) and ")" not in part
        for inner, _ in commands(part):
            if _is_glab(inner[0]):
                yield ["$"] if cut else [_bare(a) for a in inner[1:]]


def _glab_api(words: list[str]) -> tuple[str, str] | None:
    """Only a plain GET stays readable. Fields, bodies, headers and unknown flags are denied."""
    paths, value_of = [], ""
    for word in words:
        name, given, value = word.partition("=")
        if short := re.match(r"-i*X=?(.*)", word):
            name, given, value = "--method", short[1], short[1]
        if value_of and not word.startswith("-"):
            name, given, value = value_of, "=", word
        value_of = "" if given else name
        if name == "--method" and (given and value.upper() != "GET"):
            return _GITLAB
        if name in {"--method", "--hostname", "--jq", "--output"}:
            continue
        value_of = ""
        if word.startswith("-") and word not in {"-i", "--include", "--paginate", "--silent"}:
            return _GITLAB
        paths += [] if word.startswith("-") else [word]
    if any(p.partition("?")[0].strip("/").endswith("graphql") for p in paths) or value_of == "--method":
        return _GITLAB
    plain = len(paths) == 1 and _GLAB_READ.fullmatch(paths[0]) and not re.search(r"\.\.|%2e", paths[0], re.I)
    return None if plain else _GITLAB_ASK


def _glab_verdict(words: list[str]) -> tuple[str, str] | None:
    words = [w for w in words if not re.fullmatch(r"\d?>(&\d|/dev/null)", w)]
    asked = words[-1:] in (["-h"], ["--help"]) and not any(w[0] in "-$" for w in words[:-1])
    if asked or words in ([], ["version"], ["--version"], ["-v"]):
        return None
    names: list[str] = []
    skip = False
    for index, word in enumerate(words):
        if skip or word.startswith(("--repo=", "-R")) and word != "-R":
            skip = False
        elif word in {"-R", "--repo"}:
            skip = True
        elif word == "api" and not names:
            return _glab_api(words[index + 1 :])
        elif word.startswith("-") or len(names) == 2:
            break
        else:
            names.append(word)
    if names in (["release", "list"], ["release", "view"]):
        return None
    reads = len(names) == 2 and names[1] in {"diff", "list", "status", "view"}
    return _GITLAB_ASK if reads and names[0].isalpha() and names[0] not in _GLAB_SECRETS else _GITLAB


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


@cache
def _file_rules() -> dict[str, object]:
    with suppress(OSError):
        rules = runpy.run_path(os.path.join(os.path.dirname(__file__), "_plugin_read.py")).get("FILE_RULES")
        if isinstance(rules, dict):
            return rules
    return {}


def _plain_file(path: str, root: str) -> bool:
    """Whether this names a regular file below the root, with no link, `..` or second name on the way."""
    rest = path.removeprefix(root)
    private = _file_rules().get("_private")
    if rest == path or not rest.startswith("/") or not callable(private) or private(rest):
        return False
    info = os.lstat(path)
    direct = os.path.realpath(path) == os.path.realpath(root) + rest
    return direct and stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _source_roots(cwd: str) -> Iterator[str]:
    """Configured source folders. Skip links, system folders and any folder that holds the home folder."""
    home, base, work = (
        os.path.realpath(os.path.expanduser("~")).lower() + "/",
        os.path.realpath(cwd),
        _Paths(),
    )
    repos = _settings(cwd).get("repos")
    for repo in repos if isinstance(repos, list) else []:
        raw = repo.get("root") if isinstance(repo, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            continue
        root = os.path.normpath(os.path.join(base, os.path.expanduser(raw)))
        if root == work.follow(root) and not protected(root) and not home.startswith(root.lower() + "/"):
            yield root


def _safe_read(path: object, plugin_root: str, cwd: str) -> bool:
    if not isinstance(path, str):
        return False
    with suppress(OSError, ValueError, _TooLong):
        plugin_path = _file_rules().get("_plugin_path")
        if callable(plugin_path) and isinstance(info := plugin_path(path, plugin_root), os.stat_result):
            return stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        if path.startswith(plugin_root + "/"):
            return False
        private = _file_rules().get("_private")
        if _SOURCE.fullmatch(path) and callable(private) and not private(path):
            return any(_plain_file(path, root) for root in _source_roots(cwd))
    return False


def _raw_console_hit(paths: list[str], folder: str, work: _Paths, *, runs_dir: bool = False) -> str:
    for raw in paths:
        token = raw.lstrip("<")
        if not token or token.startswith("-"):
            continue
        spelled = work.spellings(token, folder)
        if "console-raw" in token or "console-raw.jsonl" in spelled:
            return "DENY"
        if runs_dir and re.search(r"(?m)(?:^|/)\.dokimos/runs(?:/|$)", spelled):
            return "DENY"
    return ""


def _check_raw_console(tool: str, tool_input: dict[str, object], work: _Paths) -> tuple[str, str] | None:
    hit = ""
    if tool in {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit"}:
        target = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        hit = work.question(partial(_raw_console_hit, [target], "", work))
    elif tool in {"Grep", "Glob"}:
        if any("console-raw" in str(tool_input.get(k) or "") for k in ("glob", "pattern")):
            return _RAW_CONSOLE
        path = str(tool_input.get("path") or "")
        hit = work.question(partial(_raw_console_hit, [path], "", work, runs_dir=True))
    elif tool == "Bash":
        command = str(tool_input.get("command", ""))
        if "console-raw" in command:
            return _RAW_CONSOLE
        for args, here in commands(command):
            tokens = [t.strip("'\"") for t in args[1:]]
            if hit := work.question(partial(_raw_console_hit, tokens, here, work)):
                break
        return _RAW_CONSOLE if hit == "DENY" else ("ask", hit) if hit else None
    return _RAW_CONSOLE if hit == "DENY" else None


def _tier_one_two(tool: str, tool_input: dict[str, object], *, safe: bool = False) -> tuple[str, str] | None:
    found: list[tuple[str, str]] = []
    if re.match(r"mcp__.*(jira|atlassian)", tool, re.I):
        if not re.match(r"^(get|search|list)(?:_|[A-Z]|$)", tool.split("__")[-1]):
            found.append(_JIRA)
    work = _Paths()
    if not safe and (raw := _check_raw_console(tool, tool_input, work)):
        found.append(raw)
    if tool in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:  # Only the user widens a Standing Approval.
        path = os.path.normpath(str(tool_input.get("file_path") or tool_input.get("notebook_path")))
        if grant := work.question(partial(approval, [path], "", work)):
            found.append(("ask", grant))
    if tool == "Bash":
        for args, here in commands(tool_input.get("command", "")):
            _check_command(args, found)
            if grant := work.question(partial(_changed_settings, args, here, work)):
                found.insert(0, ("ask", grant))
    return max(found, key=lambda item: item[0] == "deny") if found else None


def decide(event: object, plugin_root: str, cwd: str) -> tuple[str, str] | None:
    if not isinstance(event, dict) or not isinstance(tool := event.get("tool_name", ""), str):
        return None
    tool_input = event["tool_input"] if tool and isinstance(event.get("tool_input"), dict) else {}
    safe_launcher = tool == "Bash" and _safe_dokimos(tool_input.get("command", ""), plugin_root, cwd)
    if blocked := _tier_one_two(tool, tool_input, safe=safe_launcher):
        return blocked
    if tool in _DOKIMOS_MCP:
        return ("allow", "Dokimos MCP tool.")
    if safe_launcher:
        return ("allow", "Safe Dokimos launcher command.")
    if tool == "Read" and _safe_read(tool_input.get("file_path"), plugin_root, cwd):
        return ("allow", "Dokimos plugin or configured source file.")
    if tool in {"Grep", "Glob"}:
        search = _file_rules().get("_safe_search")
        if callable(search) and search(tool, tool_input, plugin_root):
            return ("allow", "Dokimos plugin source search.")
    return None
