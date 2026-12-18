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
live sign-in check. Another connection cannot claim that lock. An open page
still needs permission before discarding drafts.

Expiry, a closed or crashed window, an approved reset after a popup stop,
changed browser settings, a switch to temporary mode and MCP shutdown still
close Chromium and release the lock after draining saved writes. The Shared
Browser keeps its separate lifecycle under ADR-0002.
