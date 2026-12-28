# 13. Each browser host keeps its own page lifecycle

Status: Accepted

The local `Browser` and the shared-browser owner both drive a `LivePage`, but
they react differently when a call ends badly. The local host closes an expired
browser and waits for recovery. The shared owner keeps Chrome running, replaces
its tabs on reset, and has states the local host never needs, such as sign-in
required and verified reset (ADR-0002). Each host decides what happens after a
call by its own rules.

## Considered options

- One lifecycle object shared by both hosts: rejected. The rules differ by
  design, so a shared object only moves each host's rules into branches, and
  deleting it would not make anything more complex.
- Tidying each host on its own terms: chosen. The local host keeps one blocked
  reason, and both hosts share only the prior-activity summary.

## Consequences

A fix to one host's lifecycle does not reach the other. Check both hosts when a
`LivePage` health rule changes.

## Amendment, 2026-12-18

A healthy default-mode reset with `reload_auth=true` opens one blank tab before
closing the old tab in the same Saved Profile. This discards drafts, Snapshot
Refs and tab storage while keeping session-only sign-in and the profile lock for
the life of the connection. A fresh Info-only Check reports `page=blank` and
`profile=owned` when this connection can continue without a reset or a competing
live sign-in check. Another connection cannot claim that lock.
Follow ADR-0005 for open tabs. Only default mode with `headless=true` can
reset without asking permission to discard drafts.

Expiry, a closed or crashed window, an approved reset after a popup stop,
changed browser settings, a switch to temporary mode and MCP shutdown still
close Chromium and release the lock after draining saved writes. The Shared
Browser keeps its separate lifecycle under ADR-0002.

## Amendment, 2026-12-24

Default setup used to open a temporary Chromium just to release the Saved
Profile and run separate headless sign-in checks before MCP opened the same app.
A default reset with `reload_auth=false` now closes the browser, releases the
profile, reports unassigned activity and clears any stop. Temporary Chromium
starts on the next action or ordinary snapshot. Until then an Info-only Check
reports `page=none`.

Setup opens an UNCHECKED Saved Profile directly in MCP and verifies sign-in
and the active Agency there. Ordinary `goto` checks intermediate redirects
for sign-in URLs and disallowed hosts, as the live sign-in check does. On
expiry the local host withholds page content, closes Chromium and unlocks the
profile. A direct HTTP 401 on navigation also expires the session. Background
401s still get a separate check.

For MCP setup, `auth login --no-verify` checks the landing URL and leaves the
saved sign-in UNCHECKED. Standalone login still reopens the profile to verify
persistence by default. Shared Browser keeps its existing checks.

This reduces repeat setup from two launches to one and open-tab login from
five to two. Deferring only the temporary browser would leave duplicate live
checks. A new MCP login tool would mix personal sign-in with browser control
and expand the tool definitions (ADRs 0001, 0007 and 0014).

## Connection loss (0.2.2)

Both TypeScript hosts check the client before each step. A disconnect
stops the remaining actions. Keep the current gesture intact and treat
its outcome as uncertain. Local shutdown drains and closes Chrome.
The Shared Browser keeps its window, discards client evidence and
requires a reset after an interrupted operation. Reject further work
on an existing tab when its profile or settings no longer match.

## Setup and cancellation (0.2.21)

Keep personal login in the CLI. Its nine-minute budget includes startup
and reserves twenty seconds for cleanup inside the ten-minute shell limit.
Cancellation ends the request. A Shared Browser keeps its window and
requires fresh verification after an uncertain result.

Only the Info-only Check may overlap Source Map sync. It inspects the
connection without opening managed tabs or their database. Wait for both
results before accessing pages. Reject stale browser actions locally.
