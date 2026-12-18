# 5. Let a Standing Approval cover routine staging changes

Status: Accepted

## Decision

A user can allow save, create and edit in advance for one named staging Agency.
The agent then makes those changes without asking, if the Test Plan or run
report names them first. Asking before each change paused a run many times and
left the cases after it waiting for an answer.

Every other Live Effect still needs a live answer. That includes deleting,
sending and commanding equipment, and a save that also does one of these. The
run finishes every other case first, then asks once about the rest. An
unexpected change blocks its case.

Setup saves the approval in the private project settings after the user
confirms. Planning and runs never change it.

A shared browser has no Standing Approval, because ADR-0002 says later clients
inherit no approvals.

## Amendment (2026-12-18)

Setup gathers the optional Standing Approval with the other Workspace settings
and proposes one edit to `.dokimos/config.toml`. The Guard asks before every
settings edit. Its edit diff lets the user confirm the exact
`[standing_approval]` text, so setup skips the duplicate confirmation in chat.

## Considered options

- Ask once at the start of each run: rejected, because nothing runs while the
  user is away.
- Allow deletes of records the run created: rejected for now. The report lists
  each change for manual cleanup.
- Let the Test Plan approve its own changes: rejected, because it is written
  from untrusted ticket text.

## Consequences

The agent runs as the user, so nothing can fully stop it from editing the
settings. The settings accept only these three kinds, which limits what a wrong
or injected edit could allow.
