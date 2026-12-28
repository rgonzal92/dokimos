# Shared Browser

Default is per connection. WSL needs WSLg and default mode. Only with consent set `[browser]
shared = true` with `headless = false`. Dokimos verifies native Linux, the display and the
browser executable when the Shared Browser first opens. Later sessions can see earlier drafts,
history and Agency choices. Real Claude Code exit and `/clear` are unverified. Stopping the
entire session may stop Chrome.
Recommend saving work and requesting release before logout, shutdown or update. Interrupted
cleanup can permanently block sharing. Never replace a blocked profile. Returning to default
mode (`shared = false`) does not repair or close the old window. For reconnects follow
`skills/setup/recovery.md`. Verify shutdown and remove the setting before downgrade.

## Release

For a shared release request, skip setup. Ask the user to save drafts. Only with consent close
the known Shared Browser using
`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" browser release`.
Report the result and stop. No registered owner does not prove a safe profile.
