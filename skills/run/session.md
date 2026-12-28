# Expiry, reconnects and Shared Browser

If settings may have changed while connected, mode is unclear or a required update is uncertain, stop before page access or reset. Warn that disconnecting or closing tabs can lose drafts and session-only sign-in. Let the user save work. Offer one approved /mcp reconnect. Recheck doctor, tools and build. Stop on refusal, unsupported mode or doubt. Never reset for this check.

Record first expiry signal and time, idle or active, steps_completed and whether an action may have started. Keep unknowns explicit.

**Recovery only.** On repeat expiry stop for /dokimos:login. On verified expiry run one live check without asking. Expiry already released the profile. In known temporary mode ask before replacing tabs or losing drafts, then use `browser_reset` with `reload_auth=false` only if needed for release. Check while free. Shared: this only detaches. Check while idle.
`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" auth status --live`
On VALID restore once with `reload_auth=true` instead of an ordinary start and continue. On MISSING or EXPIRED stop for /dokimos:login. On errors, disagreement, BUSY, LOCK_PRESENT or restored tabs stop for /dokimos:setup. Never retry or force release.
**Ordinary start.** In the same verified conversation on the unchanged connection, including `/compact`, continue without reset. After compaction reload tool definitions before page work. On schema errors check required op and scope syntax, refresh definitions and take a fresh snapshot only with verified continuity. Never reset or replay for schema recovery. For a new connection choose by mode. Shared: take a fresh snapshot and verify sign-in and Agency. Never reuse old refs or approvals. Never reset, run setup or check live solely to reconnect.
