---
name: login
description: Check the saved staging sign-in and open the sign-in window when it is missing or expired. Add fresh to switch accounts.
argument-hint: "[fresh]"
disable-model-invocation: true
---

# /dokimos:login

Restore the staging sign-in and stop. Accept no argument or exactly `fresh`. For anything else show `/dokimos:login [fresh]` and stop.
Only the user enters credentials, in the browser window. Never request, read or type them. Jira and GitLab keep their own sign-ins. Never change settings, install packages, refresh the map or start a test here.
Run one command per shell call. Never count sign-in as a test.

1. Read the build with
   `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" doctor`.
   If setup is missing, stop and use `/dokimos:setup`.
2. Read `${CLAUDE_PLUGIN_ROOT}/skills/setup/sign-in.md` and complete its Info-only Check.
   Use this skill's launcher and paths for every bare command in the guide, including `auth login`.
3. In default mode on `page=none` without `fresh`, check the Saved Profile once offline with
   `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" auth status`.
   MISSING and UNCHECKED (including a recognized stale lock) both exit with code 1. Carry that status into the guide.
   On any other result stop as BLOCKED. For BUSY, LOCK_PRESENT or restored tabs direct the user to `/dokimos:setup`.
4. Follow the guide from **Before closing tabs** through **Visible verification**.
   For `fresh`, follow its fresh login path and tell the user to sign out in the window before switching accounts.
5. Report signed in only after verifying the visible account and active Agency.
   Otherwise report BLOCKED with the reason in one line. If expiry interrupted a run,
   ask before resuming after verification. Never replay its last action.
