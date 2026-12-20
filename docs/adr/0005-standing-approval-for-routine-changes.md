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

## Record preparation and recovery

Prefer a suitable existing record. When none is available, require an
explicit designation or an agreed selection rule. Verify the original
state and every effect before a single, named UI action. A routine save
can also send a message. Check each effect independently and repeat the
approval check at dispatch. Shared Browser approvals expire with the
Snapshot so a later client cannot use them.

A preparation attempt cannot establish a case verdict. Confirm the new
state on the same record and check the conditions again for dependent
work. If the outcome is uncertain, preserve a safe reference and show
the outstanding cleanup. Never infer a retry or permission to undo.
Restoration requires its own approval and a verified original change.

## Shared settings

A shared change can affect other users, so require a separate personal
grant even for a routine save. Limit automation to public staging display
switches with a confirmed application contract. The application must
reject a stale version at write time and supply a new version and a
unique success receipt. A reread of the same value cannot distinguish an
untouched setting from one changed twice. Confirm ownership before an
approved restore and verify its result. Otherwise leave recovery to the
user. Dependent checks require fresh evidence after either change.
