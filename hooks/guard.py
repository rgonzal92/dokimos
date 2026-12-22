import json
import os
import re
import runpy
import sys

try:
    rules = runpy.run_path(os.path.join(os.path.dirname(__file__), "_rules.py"))
except (ImportError, OSError):
    reason = "Guard unavailable. Verify plugin files and Python 3.11 or newer with tomllib."
    reply = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
    print(json.dumps({"hookSpecificOutput": reply}))
    sys.exit()

try:
    event = json.load(sys.stdin)
except ValueError:
    sys.exit()
tool = event.get("tool_name", "") if isinstance(event, dict) else ""
tool_input = event["tool_input"] if tool and isinstance(event.get("tool_input"), dict) else {}
jira = ("deny", "Dokimos only reads Jira. Changes are blocked.")
found: list[tuple[str, str]] = []
read_only_cmds = {"cat", "head", "tail", "less", "grep", "rg", "wc", "stat", "ls", "diff", "file"}
if re.match(r"mcp__.*(jira|atlassian)", tool, re.I):
    if not re.match(r"^(get|search|list)(?:_|[A-Z]|$)", tool.split("__")[-1]):
        found.append(jira)
if tool in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:  # Only the user widens a Standing Approval.
    path = str(tool_input.get("file_path") or tool_input.get("notebook_path"))
    if grant := rules["approval"]([path]):
        found.append(("ask", grant))
if tool == "Bash":
    for args, here in rules["commands"](tool_input.get("command", "")):
        words = [t.strip("'\"") for t in args]
        cmd, raw, rest = os.path.basename(words[0]), args[1:], " ".join(words[1:])
        reading = cmd in read_only_cmds or cmd == "sed" and not re.search(r"(^| )(-\w*i|--in-place)", rest)
        write_targets = [] if reading else words[-1:] if cmd in {"cp", "install", "rsync"} else words[1:]
        targets = [*write_targets, *re.findall(r"(?:>>?\|?|(?<![a-zA-Z])[wW])\s*(\S+)", " ".join(words))]
        folder = cmd in {"cp", "mv", "install", "rsync", "ln"} and rules["settings_folder"](words[-1], here)
        grant = rules["approval"](targets, here)
        if folder or grant:
            found.insert(0, ("ask", "Verify the settings folder." if folder else grant))
        if cmd == "acli" and rest != "version" and not ({"-h", "--help", "--version"} & set(raw)):
            read = r"jira (workitem (view|search|(comment|link|attachment) list)|project (view|list))"
            if not re.match(rf"({read}|(jira )?auth status)( |$)", rest):
                found.append(jira)
        if cmd == "rm" and re.search(r"(^| )-(\w*[rfR]|-recursive|-force)", rest):
            if any(map(rules["protected"], words[1:])):
                found.append(("deny", "Removing a protected folder is blocked."))
        git = re.search(r"(^| )(push .*?(-f\b|--force)|clean .*?-\w*f|reset .*?--hard)", rest)
        sql = re.search(r"\b(drop\s+(database|table)|truncate)\b", rest, re.I)
        if cmd == "git" and git:
            found.append(("ask", "Confirm this destructive Git command."))
        if cmd in {"psql", "sqlite3", "mysql", "sqlcmd", "echo"} and sql:
            found.append(("ask", "Confirm this destructive SQL statement."))
        if cmd in {"curl", "wget", "xh"} and rules["external"](rest):
            found.append(("ask", "Confirm this HTTP write to an unlisted or unclear host."))
if found:
    first_deny_or_ask = max(found, key=lambda item: item[0] == "deny")
    reply = dict(zip(("permissionDecision", "permissionDecisionReason"), first_deny_or_ask, strict=True))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **reply}}))
