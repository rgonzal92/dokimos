import json
import os
import re
import sys
import tomllib
from contextlib import suppress

try:
    event = json.load(sys.stdin)
except ValueError:
    sys.exit()
tool, decision = event.get("tool_name", "") if isinstance(event, dict) else "", ""
tool_input = event["tool_input"] if tool and isinstance(event.get("tool_input"), dict) else {}
config_path = re.compile(r"\.dokimos/[./]*config\.toml\b")
read_only_cmds = {"cat", "head", "tail", "less", "grep", "rg", "wc", "stat", "ls", "diff", "file"}
if re.match(r"mcp__.*(jira|atlassian)", tool, re.I):
    decision = "" if re.match(r"^(get|search|list)(?:_|[A-Z]|$)", tool.split("__")[-1]) else "deny"
if tool in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:  # Only the user widens a Standing Approval.
    path = str(tool_input.get("file_path") or tool_input.get("notebook_path"))
    decision = decision or ("ask" if config_path.search(path) else "")
if tool == "Bash":
    command = re.sub(r"""(?ms)<<-?\s*(['"]?)(\w+)\1[ \t]*\n.*?^\t*\2$""", "", tool_input.get("command", ""))
    parts = re.findall(r"""(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^;&|\s'"])+|[;&|\n]+""", command)
    args: list[str] = []
    for token in [*parts, ";"]:
        if token[0] not in ";&|\n" and (args or not re.match(r"^(sudo|env|command|exec|--)$|^\w+=", token)):
            args.append(token)
        if token[0] not in ";&|\n" or not args:
            continue
        words = [t.strip("'\"") for t in args]
        cmd, raw, args, rest = os.path.basename(words[0]), args[1:], [], " ".join(words[1:])
        reading = cmd in read_only_cmds or cmd == "sed" and not re.search(r"(^| )(-\w*i|--in-place)", rest)
        write_targets = [] if reading else words[-1:] if cmd in {"cp", "install", "rsync"} else words[1:]
        targets = [*write_targets, *re.findall(r"(?:>>?\|?|(?<![a-zA-Z])[wW])\s*(\S+)", " ".join(words))]
        folder = cmd in {"cp", "mv", "install", "rsync", "ln"} and re.search(r"(^|/)\.dokimos/*$", words[-1])
        if folder or any(map(config_path.search, targets)):
            decision = decision or "ask"
        if cmd == "acli" and rest != "version" and not ({"-h", "--help", "--version"} & set(raw)):
            read = r"jira (workitem (view|search|(comment|link|attachment) list)|project (view|list))"
            decision = decision if re.match(rf"({read}|(jira )?auth status)( |$)", rest) else "deny"
        if cmd == "rm" and re.search(r"(^| )-(\w*[rfR]|-recursive|-force)", rest):
            roots = {"/", "~", "$HOME", "${HOME}", "/home", "..", os.path.expanduser("~")}
            if any((p.removesuffix("/*").rstrip("/") or "/") in roots for p in rest.split()):
                decision = "deny"
        git = re.search(r"(^| )(push .*?(-f\b|--force)|clean .*?-\w*f|reset .*?--hard)", rest)
        sql = re.search(r"\b(drop\s+(database|table)|truncate)\b", rest, re.I)
        if cmd == "git" and git or cmd in {"psql", "sqlite3", "mysql", "sqlcmd", "echo"} and sql:
            decision = decision or "ask"
        verb = r"(-X|--(request|method)[ =])?\s*(?i:POST|PATCH|PUT|DELETE)\b"
        write = rf"(^| )({verb}|-[dFT]|--(data|json|post-|form|upload-file))"
        if cmd in {"curl", "wget", "xh"} and re.search(write, rest):
            hosts = {"localhost", "127.0.0.1"}
            with suppress(OSError, ValueError, KeyError, TypeError), open(".dokimos/config.toml", "rb") as fh:
                if isinstance(allowed := tomllib.load(fh)["app"]["allowed_hosts"], list):
                    hosts.update(h.lower() for h in allowed if isinstance(h, str))
            urls = re.findall(r"https?://([^/?#\s]+)", rest.lower())
            if not urls or any("@" in h or h not in hosts and h.split(":")[0] not in hosts for h in urls):
                decision = decision or "ask"
if decision:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision}}))
