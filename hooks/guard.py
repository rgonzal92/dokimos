import json
import os
import re
import sys

try:
    event = json.load(sys.stdin)
except ValueError:
    sys.exit()
tool, decision = event.get("tool_name", "") if isinstance(event, dict) else "", ""
if re.match(r"mcp__.*(jira|atlassian)", tool, re.I):
    if not re.match(r"^(get|search|list)(?:_|[A-Z]|$)", tool.split("__")[-1]):
        decision = "deny"
if tool == "Bash":
    command = event.get("tool_input", {}).get("command", "")
    command = re.sub(r"""(?ms)<<-?[ \t]*(['"]?)(\w+)\1[ \t]*\n.*?^\t*\2$""", "", command)
    parts = re.findall(r"""(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^;&|\s'"])+|[;&|\n]+""", command)
    args: list[str] = []
    for token in [*parts, ";"]:
        if token[0] not in ";&|\n":
            if not args and re.match(r"^(sudo|env|command|exec|--)$|^\w+=", token):
                continue
            args.append(token)
            continue
        if not args:
            continue
        cmd, raw, args = os.path.basename(args[0].strip("'\"")), args[1:], []
        rest = " ".join(t.strip("'\"") for t in raw)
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
            import tomllib

            hosts = {"localhost", "127.0.0.1"}
            try:
                with open(".dokimos/config.toml", "rb") as config:
                    allowed = tomllib.load(config)["app"]["allowed_hosts"]
                if isinstance(allowed, list):
                    hosts.update(h.lower() for h in allowed if isinstance(h, str))
            except (OSError, ValueError, KeyError, TypeError):
                pass
            urls = re.findall(r"https?://([^/?#\s]+)", rest.lower())
            if not urls or any("@" in h or h not in hosts and h.split(":")[0] not in hosts for h in urls):
                decision = decision or "ask"
if decision:
    reply = {"hookEventName": "PreToolUse", "permissionDecision": decision}
    print(json.dumps({"hookSpecificOutput": reply}))
