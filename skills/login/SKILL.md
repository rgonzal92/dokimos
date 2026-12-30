---
name: login
description: Check the saved staging sign-in and open the sign-in window when it is missing or expired. Add fresh to switch accounts.
argument-hint: "[fresh]"
disable-model-invocation: true
---

# /dokimos:login

Accept no argument or `fresh`. Use
`${CLAUDE_PLUGIN_ROOT}/skills/setup/browser.md`.
Only the user enters credentials in the browser. Check the visible account
and scope before reporting success. Stop after sign-in.
