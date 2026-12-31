---
name: login
description: Check the saved staging sign-in and open the sign-in window when it is missing or expired. Add fresh to switch accounts.
argument-hint: "[fresh]"
disable-model-invocation: true
---

# /dokimos:login

Accept no argument or `fresh`.
Only the user enters credentials in the browser. Check the visible account
and scope before reporting success. Stop after sign-in.

## Browser sign-in and recovery

Use `doctor` or setup preflight, then call `browser_snapshot` with only
`info_only=true`. Check the build, mode and connection before page access.
Check one connection at a time. If settings changed or the build differs,
reconnect. Keep profile storage and credentials private.

Use offline `auth status` in default mode. When login is needed, use
`auth login --no-verify`; the user enters credentials in the visible
window. Once the login window closes, use `browser_reset` with
`reload_auth=true` and verify the actual account, role and active scope.
For a fresh login have the user sign out before switching accounts.

Shared Browser requires native Linux and a visible Chromium. Use
`auth status --live` on an idle session. Keep Chrome open after login.
Use `browser release` when the user wants to detach. Get permission
before closing a visible tab or discarding a draft. A temporary reset
with `reload_auth=false` frees the connection without authorizing tests.

For an expired or unverified session, stop protected work and verify login.
For a lock or unexpected tabs, preserve the profile and let the user resolve
the conflict. Resume interrupted work by reviewing its last recorded evidence.
An interrupted write may have run. Never replay it to collect proof.
