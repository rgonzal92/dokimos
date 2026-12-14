import json
import os
import re
import sys

try:
    event = json.load(sys.stdin)
except ValueError:
    sys.exit()
tool = event.get("tool_name", "") if isinstance(event, dict) else ""
decision = ""
if re.match(r"mcp__.*(jira|atlassian)", tool, re.I):
    if not re.match(r"^(get|search|list)(?:_|[A-Z]|$)", tool.split("__")[-1]):
        decision = "deny"
if tool == "Bash":
    command = event.get("tool_input", {}).get("command", "")
    command = re.sub(r"""<<-?\s*['"]?(\w+)['"]?[^\n]*\n.*?^\s*\1$""", "", command, flags=re.M | re.S)
    parts = re.findall(r"""(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^;&|\s'"])+|[;&|\n]+""", command)
    args: list[str] = []
    for token in [*parts, ";"]:
        if token[0] not in ";&|\n":
            if not args and re.match(r"^(sudo|env|command|exec|--)$|^\w+=", token):
                continue
            args.append(token.strip("'\""))
            continue
        if not args:
            continue
        cmd, rest, args = os.path.basename(args[0]), " ".join(args[1:]), []
        if cmd == "acli" and not re.search(r"^version$|(^| )(-h|--help|--version)( |$)", rest):
            read = r"jira (workitem (view|search|(comment|link|attachment) list)|project (view|list))"
            if not re.match(rf"({read}|(jira )?auth status)( |$)", rest):
                decision = "deny"
        if cmd == "rm" and re.search(r"(^| )-(\w*[rfR]|-recursive|-force)", rest):
            roots = {"/", "~", "$HOME", "${HOME}", "/home", "..", os.path.expanduser("~")}
            if any((p.removesuffix("/*").rstrip("/") or "/") in roots for p in rest.split()):
                decision = "deny"
        git = r"(push .*?(-f\b|--force)|clean .*?-\w*f|reset .*?--hard)"
        sql = re.search(r"\b(drop\s+(database|table)|truncate)\b", rest, re.I)
        if (cmd == "git" and re.match(git, rest)) or (
            sql and cmd in {"psql", "sqlite3", "mysql", "sqlcmd", "echo"}
        ):
            decision = decision or "ask"
        write = (
            r"(^| )((-X|--request[ =]|--method[ =])?\s*(?i:POST|PATCH|PUT|DELETE)\b|-d|--(data|json|post-))"
        )
        if cmd in {"curl", "wget", "xh"} and re.search(write, rest):
            hosts = {"localhost", "127.0.0.1"}
            try:
                with open(".dokimos/config.toml", encoding="utf-8") as config:
                    app = re.search(r"(?ms)^\s*\[app].*?(?=^\s*\[|\Z)", re.sub("#.*", "", config.read()))
                if app and (allowed := re.search(r"(?m)^\s*allowed_hosts\s*=\s*\[([^]]*)]", app[0])):
                    hosts.update(re.findall(r"""['"]([\w.:-]+)['"]""", allowed[1].lower()))
            except (OSError, ValueError):
                pass
            urls = re.findall(r"https?://([^/?#\s]+)", rest.lower())
            if not urls or any("@" in h or h not in hosts and h.split(":")[0] not in hosts for h in urls):
                decision = decision or "ask"
if decision:
    reply = {"hookEventName": "PreToolUse", "permissionDecision": decision}
    print(json.dumps({"hookSpecificOutput": reply}))
