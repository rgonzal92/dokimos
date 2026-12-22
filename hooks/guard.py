import json
import os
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

plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if decision := rules["decide"](event, plugin_root, os.getcwd()):
    reply = dict(zip(("permissionDecision", "permissionDecisionReason"), decision, strict=True))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **reply}}))
