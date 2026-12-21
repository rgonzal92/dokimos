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
tool, decision = event.get("tool_name", "") if isinstance(event, dict) else "", ""
tool_input = event["tool_input"] if tool and isinstance(event.get("tool_input"), dict) else {}
reason = ""
read_only_cmds = {"cat", "head", "tail", "less", "grep", "rg", "wc", "stat", "ls", "diff", "file"}
if re.match(r"mcp__.*(jira|atlassian)", tool, re.I):
    decision = "" if re.match(r"^(get|search|list)(?:_|[A-Z]|$)", tool.split("__")[-1]) else "deny"
if tool in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:  # Only the user widens a Standing Approval.
    path = str(tool_input.get("file_path") or tool_input.get("notebook_path"))
    reason = rules["approval"]([path])
    if reason:
        decision = "ask"
if tool == "Bash":
    for args in rules["commands"](tool_input.get("command", "")):
        words = [t.strip("'\"") for t in args]
        cmd, raw, rest = os.path.basename(words[0]), args[1:], " ".join(words[1:])
        reading = cmd in read_only_cmds or cmd == "sed" and not re.search(r"(^| )(-\w*i|--in-place)", rest)
        write_targets = [] if reading else words[-1:] if cmd in {"cp", "install", "rsync"} else words[1:]
        targets = [*write_targets, *re.findall(r"(?:>>?\|?|(?<![a-zA-Z])[wW])\s*(\S+)", " ".join(words))]
        folder = cmd in {"cp", "mv", "install", "rsync", "ln"} and re.search(r"(^|/)\.dokimos/*$", words[-1])
        grant = rules["approval"](targets)
        if folder or grant:
            reason = "Verify the settings folder." if folder else grant
            decision = decision or "ask"
        if cmd == "acli" and rest != "version" and not ({"-h", "--help", "--version"} & set(raw)):
            read = r"jira (workitem (view|search|(comment|link|attachment) list)|project (view|list))"
            decision = decision if re.match(rf"({read}|(jira )?auth status)( |$)", rest) else "deny"
        if cmd == "rm" and re.search(r"(^| )-(\w*[rfR]|-recursive|-force)", rest):
            if any(map(rules["protected"], words[1:])):
                decision = "deny"
        git = re.search(r"(^| )(push .*?(-f\b|--force)|clean .*?-\w*f|reset .*?--hard)", rest)
        sql = re.search(r"\b(drop\s+(database|table)|truncate)\b", rest, re.I)
        if cmd == "git" and git or cmd in {"psql", "sqlite3", "mysql", "sqlcmd", "echo"} and sql:
            decision = decision or "ask"
        if cmd in {"curl", "wget", "xh"} and rules["external"](rest):
            decision = decision or "ask"
if decision:
    reply = {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason or "Check this protected operation.",
    }
    print(json.dumps({"hookSpecificOutput": reply}))
