# 5. Let a Standing Approval cover routine staging changes

> Current routine approval uses the workspace write policy and its trust receipt. The standing approval setting below is historical. Non-policy effects still require explicit personal authorization.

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

## Amendment (2026-12-22)

One live answer creates an Approved Goal. It covers every step toward the
named target and effect until that run ends. Agents had read "a change that
was not named" as any step, so they asked again to open a picker, search,
select a row or enter a time. Only Live Effects need approval.

The answer to the end question or a direct instruction in the current
conversation creates the goal. Tickets, plans, pages, saved intent and
earlier runs never do. Nothing carries into a later run. A different target,
a different effect or a delete outside the approved cleanup still asks. A
final action that may already have been sent is never repeated.

A Shared Browser still has no Standing Approval. An Approved Goal works there
for the current run, and a later client does not inherit it. Preparation,
shared settings and `effects.allow` keep their separate approvals.

The agent works out a time window from the clock in the Info-only Check, so
an approved goal needs no new answer when a start time passes before the
final action.

Rejected: save equipment approvals across runs. A saved approval would let a
later run command equipment with nobody watching, under conditions the user
never saw.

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

## Amendment on same-run restore and headless open tabs (2026-12-22)

A matching Standing Approval also covers restoring a non-shared staging record
prepared solely under Standing Approval in the same run (`restore` naming the
verified original batch and `cleanup="none"`), when the restore uses only the
allowed routine effects (`save`, `create` or `edit`) and passes dispatch-time
re-verification. Restoring with `delete`, `send` or `command`, restoring a
shared setting, or restoring a record prepared via `effects.allow` still
requires `effects.allow`.

In default (non-shared) mode, `browser_snapshot` with `info_only=true` appends
`headless=true` or `headless=false` to the settings line. With `headless=true`,
a prior `page=open` tab resets directly without prompting for interactive
drafts; `headless=false` keeps the draft-loss warning and confirmation prompt.

Deferred without implementation: opt-in Standing Approval for Shared Browser
(kept off per ADR-0002 unless `shared = true` is actively used) and
configurable `[browser]` wait/settle timeouts (deferred unless live Run Reports
show recurring 2 s settle or 4 s wait blocks).

## Amendment on leaving an edited field (2026-12-22)

Only a step the agent sends may cause a write. Leaving a field can save
a draft, including one that a person started. Count that effect when
authorizing the step. A Snapshot, wait, check, refusal or batch boundary
does not move focus. Automatic blur caused unrequested saves and closed
pickers, so the agent must explicitly request any Tab.

Keep a click as one gesture. Cancelling a release after the press could
swallow a person's stop click or leave a hold-to-run control engaged.
A page can still reorder records while a click leaves a field. Leave the
field deliberately, then check the record again before acting. If a
picker is open, inspect its options before choosing one.

## Amendment on staging wait limits (2026-12-23)

`[browser]` now accepts `settle_timeout_seconds` (2 to 10, default 2) and
`wait_timeout_seconds` (4 to 15, default 4). This resolves the wait and settle
item deferred above, because slow staging responses left
`incomplete_requests` and `graphql_incomplete` that no later check could
clear. ADR 0001 later raised the settle limit to 2 to 30 seconds, default 10.
They are upper limits. A quiet page still returns after 50 ms, and a
response slower than the limit still blocks. Neither setting grants an
approval. Both are part of the Shared Browser identity, so a changed limit
needs a release first.

## Amendment on confirm boxes (0.2.18)

Accepting a browser dialog carries out the effect that its message describes.
It needs the approval that covers that effect, and an Approved Goal for the
action includes its confirm box. A Standing Approval never covers accepting a
delete, a message or a command.

## Target Agency (0.2.21)

A root-level `target_agency` names the expected visible selection for
setup and login in either browser mode. It conveys no authority to switch
or make changes. A conflict blocks verification. Keep the Start Check
independent and verify the screen again after an approved switch.

## Amendment on workspace write policy, owned cleanup, and version-cas (0.2.47)

A trusted non-production Workspace (see ADR-0006 `workspaces.trust`) may declare
`[policy].allow_writes` (`create`, `edit`, `save`, `cleanup_owned`) for
non-shared browser runs on non-shared records. When `[standing_approval]` is
also configured, its agency/scope and optional role checks still apply.
`cleanup_owned` permits deleting only records tracked in the ledger's
`created_records` table for the active run; non-owned deletes, sends, equipment
commands, and shared settings still require personal approval in `effects.allow`.

For shared staging settings, `protection: "version-cas"` generalizes the
contract beyond On/Off display switches while retaining the staging check,
monotonic version (`v{n}` to `v{n+1}`), operation/receipt CAS verification,
and required `effects.allow` grant. Cleanups of owned records compare stored
versions and leave concurrent external modifications intact.
