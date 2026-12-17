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
given, settings = event.get("tool_input", {}) if tool else {}, re.compile(r"\.dokimos/[./]*config\.toml\b")
reads = {"cat", "head", "tail", "less", "grep", "rg", "wc", "stat", "ls", "diff", "file"}
if re.match(r"mcp__.*(jira|atlassian)", tool, re.I):
    if not re.match(r"^(get|search|list)(?:_|[A-Z]|$)", tool.split("__")[-1]):
        decision = "deny"
if tool in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:  # Only the user widens a Standing Approval.
    decision = "ask" if settings.search(str(given.get("file_path") or given.get("notebook_path"))) else ""
if tool == "Bash":
    command = re.sub(r"""(?ms)<<-?[ \t]*(['"]?)(\w+)\1[ \t]*\n.*?^\t*\2$""", "", given.get("command", ""))
    parts = re.findall(r"""(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^;&|\s'"])+|[;&|\n]+""", command)
    args: list[str] = []
    for token in [*parts, ";"]:
        if token[0] not in ";&|\n" and (args or not re.match(r"^(sudo|env|command|exec|--)$|^\w+=", token)):
            args.append(token)
        if token[0] not in ";&|\n" or not args:
            continue
        words = [t.strip("'\"") for t in args]
        cmd, raw, args, rest = os.path.basename(words[0]), args[1:], [], " ".join(words[1:])
        reading = cmd in reads or cmd == "sed" and not re.search(r"(^| )(-\w*i|--in-place)", rest)
        named = [] if reading else words[-1:] if cmd in {"cp", "install", "rsync"} else words[1:]
        if any(map(settings.search, [*named, *re.findall(r">\|?\s*(\S+)", " ".join(words))])):
            decision = decision or "ask"
        if cmd == "acli" and rest != "version" and not ({"-h", "--help", "--version"} & set(raw)):
            read = r"jira (workitem (view|search|(comment|link|attachment) list)|project (view|list))"
            if not re.match(rf"({read}|(jira )?auth status)( |$)", rest):
                decision = "deny"
        if cmd == "rm" and re.search(r"(^| )-(\w*[rfR]|-recursive|-force)", rest):
            roots = {"/", "~", "$HOME", "${HOME}", "/home", "..", os.path.expanduser("~")}
            if any((p.removesuffix("/*").rstrip("/") or "/") in roots for p in rest.split()):
                decision = "deny"
        git = r"(push .*?(-f\b|--force)|clean .*?-\w*f|reset .*?--hard)"
        sql = re.search(r"\b(drop\s+(database|table)|truncate)\b", rest, re.I)
        sql_tool = cmd in {"psql", "sqlite3", "mysql", "sqlcmd", "echo"}
        if (cmd == "git" and re.search(rf"(^| ){git}", rest)) or (sql_tool and sql):
            decision = decision or "ask"
        verb = r"(-X|--(request|method)[ =])?\s*(?i:POST|PATCH|PUT|DELETE)\b"
        write = rf"(^| )({verb}|-[dFT]|--(data|json|post-|form|upload-file))"
        if cmd in {"curl", "wget", "xh"} and re.search(write, rest):
            hosts = {"localhost", "127.0.0.1"}
            with suppress(OSError, ValueError, KeyError, TypeError):
                with open(".dokimos/config.toml", "rb") as config:
                    allowed = tomllib.load(config)["app"]["allowed_hosts"]
                hosts.update(h.lower() for h in allowed if isinstance(allowed, list) and isinstance(h, str))
            urls = re.findall(r"https?://([^/?#\s]+)", rest.lower())
            if not urls or any("@" in h or h not in hosts and h.split(":")[0] not in hosts for h in urls):
                decision = decision or "ask"
if decision:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision}}))
