# Verify the Saved Profile

Await one browser call at a time. Doctor checks local readiness only. Check browser_act,
browser_snapshot and browser_reset. When available, run the Info-only Check (`browser_snapshot`
with info_only=true alone) once per connection before page access or reset. It proves no
sign-in. Trust matching build hashes from doctor and this check with `installed=match` for tool
definitions. Require `act=field_state` for field checks.

For absent tools, stale connections, settings changes, build or tool errors, LOCK_PRESENT, BUSY
or restored tabs, follow `skills/setup/recovery.md` before proceeding. Stop on unsafe
permissions, symlinks (including a linked home) or unexpected errors. Never read credentials,
profile files or old login data.

Skip redundant resets and live checks only while tools, build and identity remain verified in
this conversation on this connection. Recheck visible sign-in and Agency after reconnecting.
Never reset a healthy shared page just to reconnect.

## Before closing tabs

On `page=none` or `page=blank` skip the close prompt and temporary reset. On blank with
`profile=owned` go straight to visible verification without a live check. Reuse the tab unless
`settings=changed` requires a saved reload first.

Use doctor’s offline Saved Profile status. For MISSING skip the live check. Before any approval
covering login explain the private profile under ~/.local/share/dokimos/profiles. It can retain
history and site data. Cookies may lack OS keyring protection. Existing encrypted sign-ins
remain untouched.

In default mode on `page=open` with `headless=true`, reset directly without asking about
drafts. This does not approve login. Never inspect the prior page.

On `page=open` with `headless=false` or in Shared Browser mode (`page=unknown`), let the user
save drafts. Closing tabs can lose drafts and session-only sign-in. Shared checks can open a
visible browser. Explain why and ask once up front for closure, any live check, personal login
if needed and reload on VALID. For all approvals stop if declined or unanswered and respect
client prompts.

Only on open or unknown, after any required approval, use `browser_reset` with
`reload_auth=false` to free the profile. This only detaches from a shared window. Never reset
to check a build. Never visit protected pages in temporary mode.

## Check or renew sign-in

For UNCHECKED or after freeing this connection's Saved Profile run `auth status --live` once
with the profile free or Shared Browser idle. This is read-only and headless in default mode.
Proceed without asking on none or blank. Do not repeat without a state change.

For MISSING or EXPIRED get explicit permission in one approval for profile creation if needed,
personal login and reload on VALID unless already covered above. Never ask twice. Only then run
`auth login`. Have the user sign in personally within ten minutes. In default mode close the
window. In shared mode close only the sign-in tab and any provider tabs, not Chrome.

Login verifies sign-in itself. Require VALID after closing or stop as BLOCKED. Skip a second
live check. On VALID from either command reload once without asking again. For reload use
`browser_reset` with `reload_auth=true`.

## After every reset

After any reset compare the build with doctor. Expect one blank tab in default mode. Stop on
failure or mismatch. Record prior counts outside cases. For anything beyond background
`unassigned_graphql` pause and ask before page access.

## Visible verification

Verify visible sign-in on the approved page. Stop on disagreement. Keep details local.

On every path, including after reset, reconnect, login, expiry or a switch, check the visible
active selection in the correct tab first. In default mode with Standing Approval, verify
`[standing_approval].agency` against the Info-only Check's approval. If another Agency is
active, switch to the approved Agency by exact unique visible name without asking.

Without Standing Approval (`approval=none`, including Shared Browser), ask for the intended
Agency. On mismatch stop for personal correction or ask the user to authorize one exact unique
visible choice.

Re-read independently after any switch and confirm the Agency. Stop as BLOCKED for a missing,
duplicated or uncertain choice or conflicting approval. Never replay or count-match selection.
An Intent Locator proves no identity. Keep IDs local.
