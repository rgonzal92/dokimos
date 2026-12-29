# Verify the Saved Profile

Await one browser call at a time. Use the latest setup preflight as the local build
check during setup, or doctor for standalone login. Check browser_act,
browser_snapshot and browser_reset. When available, run the Info-only Check (`browser_snapshot`
with info_only=true alone) once per connection before page access or reset. It proves no
sign-in. Trust matching build hashes from the local check and this check with `installed=match` for tool
definitions. Require `act=field_state` for field checks.

Use `skills/setup/recovery.md` to interpret preflight profile and owner states.
For absent tools, stale connections, settings changes, build or tool errors, LOCK_PRESENT, BUSY
or restored tabs, follow `skills/setup/recovery.md` before proceeding. Stop on unsafe
permissions, symlinks (including a linked home) or unexpected errors. Never read credentials,
profile files or old login data.

Skip redundant resets and live checks on a verified connection in this conversation.
Ask before reconnecting. Recheck tools, mode and build, then repeat **Visible verification**
before use. Only for a routine reconnect to a healthy Shared Browser, keep its page and go
straight to those visible checks with a fresh Snapshot. Discard old Refs and approvals.

## Before closing tabs

On `page=none` or `page=blank` skip the close prompt. On blank with `profile=owned` skip
the live check and verify visibly unless a fresh login was requested. Reuse the tab unless
`settings=changed` requires a saved reload first.

In default mode without `profile=owned`, reuse the Saved Profile status from the current
preflight or `/dokimos:login`. If neither supplied a status, run `auth status` once offline.
For MISSING skip the live check.

Before any approval covering login explain the private profile under ~/.local/share/dokimos/profiles.
It can retain history and site data. Cookies may lack OS keyring protection. Existing encrypted
sign-ins remain untouched.

In default mode on `page=open` with `headless=true`, skip the draft prompt.
This does not approve login. Never inspect the prior page.

On `page=open` with `headless=false` or in Shared Browser mode (`page=unknown`), let the user
save drafts. Closing tabs can lose drafts and session-only sign-in. Shared checks can open a
visible browser. Explain why and ask once up front for closure, any live check, personal login
if needed and reload for verification. For all approvals stop if declined or unanswered and respect
client prompts.

For MISSING, EXPIRED or a requested fresh login, get one explicit approval for profile
creation if needed, personal login and reload unless already covered above. Typing
`/dokimos:login` gives this approval. Still explain a new profile before creating it. Typing
the command never covers closing tabs that can hold drafts. Never ask twice.
Only the user signs in. Run each `auth login` with a 600000 ms shell timeout. The nine-minute
limit includes startup and cleanup. If the configured page fails to open or offers no usable
sign-in, stop as BLOCKED for personal correction. Never try another address.

After any required approval, use `browser_reset` with `reload_auth=false` to free the profile
on open or unknown, or for a requested fresh login on an owned blank tab. Otherwise skip
this temporary reset. It only detaches from a shared window. Never reset to check a build.
Never visit protected pages in temporary mode.

## Default mode

For MISSING, EXPIRED or a requested fresh login run `auth login --no-verify` only after
approval. Have the user close the window. Require UNCHECKED or stop as BLOCKED. The CLI's
plain `auth login` reopens the profile to check persistence. Here the saved browser does that.

For UNCHECKED on `page=none` or `page=blank` without `profile=owned`, open the Saved Profile
with `browser_reset` and `reload_auth=true` once. Do the same after login or after freeing
this connection's Saved Profile. Skip the separate live check.

Continue with **Visible verification**.

## Shared Browser

Unless login is already needed, run `auth status --live` once while idle. For MISSING,
confirmed EXPIRED or a requested fresh login, run `auth login` only after approval. Have
the user close only the sign-in and provider tabs, keeping Chrome open.
Require VALID from the check or login. Stop as BLOCKED on INCONCLUSIVE or any other
unverified result. Reload once with `reload_auth=true` and follow **Visible verification**.

## After expiry

Stop the interrupted action. Never replay. On repeat expiry stop as BLOCKED.
Default mode already closed the browser and freed the profile. Run `auth status --live`
once with the profile free or Shared Browser idle. On EXPIRED follow the approved personal
login flow for the configured mode. On VALID reload once with `reload_auth=true` after
any required draft consent. On INCONCLUSIVE or any other result stop as BLOCKED.
Never use the old page. Repeat **Visible verification** on the new saved tab.

## After every reset

Stop on any build mismatch or stale connection. A saved reset opens one blank tab in default mode.
A temporary reset leaves `page=none` until first use in default mode. Stop on
failure or mismatch. Record prior counts outside cases. For anything beyond background
`unassigned_graphql` pause and ask before page access.

## Visible verification

On a blank saved tab use `browser_act` once with `goto` to the configured `base_url` and
`snapshot=true`. On `auth_expired` follow **After expiry**. Otherwise stop as BLOCKED on
a failed landing, HTTP errors (including 401 or 503 in `errors_observed`), a nonzero
`evidence.http` count or an application error, even if the browser call succeeded.

VALID means the live check found no sign-in failure. It proves no identity or permission.
After login, reset, recovery, reconnect or a switch, check the account and Agency in the current tab.

**Account** — Verify the visible signed-in account. On public content, a sign-in prompt,
unclear identity or disagreement with the check, stop as BLOCKED for personal correction.
Keep details local.

**Agency** — Verify the active selection. For standalone login or a masked preflight value,
check the root `target_agency` in `.dokimos/config.toml`. If configured, compare it with
the exact visible Agency. Stop on conflicting expectations. A unique visible match needs
no Agency question in either browser mode.

In default mode with Standing Approval verify `[standing_approval].agency` against the
Info-only Check. Only this approval permits switching to its unique visible Agency without
another question. Shared Browser ignores Standing Approval.

Otherwise ask for the intended Agency only if no target was supplied. On mismatch stop
for personal correction or ask for one exact visible switch. The target alone never
authorizes switching or any Live Effect.

Re-read independently after any switch and confirm the Agency. Stop as BLOCKED for a missing,
duplicated or uncertain choice or conflicting approval. Never replay or count-match selection.
An Intent Locator proves no identity. Keep IDs local.
