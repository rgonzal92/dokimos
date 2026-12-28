---
name: login
description: Check the saved staging sign-in and open the sign-in window when it is missing or expired. Add fresh to switch accounts.
argument-hint: "[fresh]"
disable-model-invocation: true
---

# /dokimos:login

Restore the staging sign-in and stop. Accept no argument or exactly `fresh`. For anything else show `/dokimos:login [fresh]` and stop.
Only the user enters credentials, in the browser window. Never request, read or type them. Jira and GitLab keep their own sign-ins. Never change settings, install packages, refresh the map or start a test here.
Run one command per shell call.

1. Read the build with
   `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" doctor`.
   If setup is missing, stop and use `/dokimos:setup`.
2. Read `${CLAUDE_PLUGIN_ROOT}/skills/setup/sign-in.md` and complete its Info-only Check.
   A file read this way keeps its placeholders. Use the paths written in this file's commands and give bare commands such as `auth login` the same launcher prefix.
3. Without `fresh`, on `page=none`, check the saved sign-in once with
   `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" auth status --live`.
   On VALID report that the saved sign-in works and stop. On MISSING or EXPIRED keep that as the Saved Profile status and continue.
   On any other result report it and stop as BLOCKED. For BUSY, LOCK_PRESENT or restored tabs direct the user to `/dokimos:setup`.
4. Follow that guide from **Before closing tabs** through **Visible verification**. Treat `fresh` as its requested fresh login and tell the user to sign out in the window before using another account.
   Finish only when the sign-in and active Agency are visibly verified, or stop as BLOCKED.
5. Report signed in or BLOCKED with the reason in one line. If expiry interrupted a run, ask whether to resume it. Never replay its last action.
