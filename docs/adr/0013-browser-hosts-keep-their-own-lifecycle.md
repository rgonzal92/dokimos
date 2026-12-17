# 13. Each browser host keeps its own page lifecycle

Status: Accepted

The local `Browser` and the shared-browser owner both drive a `LivePage`, but they react differently when a
call ends badly. The local host closes an expired page and opens a new one on the next call. The shared owner
keeps Chrome running, replaces its tabs on reset, and has states the local host never needs, such as sign-in
required and verified reset (ADR-0002). Each host decides what happens after a call by its own rules.

## Considered options

- One lifecycle object shared by both hosts: rejected. The rules differ by design, so a shared object only
  moves each host's rules into branches, and deleting it would not make anything more complex.
- Tidying each host on its own terms: chosen. The local host keeps one blocked reason, and both hosts share
  only the prior-activity summary.

## Consequences

A fix to one host's lifecycle does not reach the other. Check both hosts when a `LivePage` health rule
changes.
