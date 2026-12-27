# 18. Saved plans keep a Coverage Ledger

Status: Accepted

A Test Plan used to be Markdown that an agent wrote by hand. The agent copied
rules and Gaps out of the Context Packet and capped the plan at 7 or 24 cases to
fit one run. Rules fell out without a trace, and a second run could not tell
which cases were left.

## Decision

Save each plan as `<plan>.plan.json`, the Coverage Ledger, and derive
`<plan>.md` from it. `core/plan` holds the rules as pure functions.
`store/plan_files.py` owns the files, `surface/_plan_seed.py` the map lookup
and `surface/_plans.py` the run journals.

- **Seed from the map.** Every entry of the Obligation Inventory becomes a row
  marked `unknown`. Whatever a lookup limit left out becomes a Gap.
  For a ticket, seed the directly matched Pages and their linked dependencies.
  An explicit resolved route prevents the keyword-only fallback. Keep keyword
  and shared-only Pages visible as leads outside the primary Inventory.
- **Finish only when every row is decided.** Dokimos refuses a final plan that
  still has an `unknown` row. One statement can leave the remaining mapped rows
  open with a reason. It cannot mark them covered, automated or excluded, and it
  cannot decide a ticket claim. A `rest` sweep that leaves a mapped rule
  uncovered, deferred or blocked gives its untouched suggested values the same
  Disposition and reason. Case links and individual value decisions take precedence.
- **A Test Case owns its links.** `obligation_ids` is the only place that says
  which case checks which Obligation. Affected Views and covered rows follow
  from it. Each Page in Affected Views lists only linked cases that name
  that Page. When a shared rule disappears from one Page, flag the cases
  that checked it there. A Page omitted by a lookup limit needs review.
- **Separate planning from batching.** A plan has no case limit. A run takes a
  batch and names deferred cases in the start's Gaps. A case needs steps
  before confirmation can make it PLANNED. Treat missing steps in saved
  plans as a blocker. Refuse an explicit selection that includes a blocked
  case and give its ID and reason. Automatic batches continue with eligible
  cases. With explicit `--cases`, notices about other deferred or blocked
  cases stay visible as Advisories. Required Gaps still block the run.
  Ticket verification keeps blocked cases in scope. Unconfirmed
  suggestions linked only to mapped rules remain Advisory leads.
- **Count, never rate.** Show the exact number for each Disposition. A
  percentage would suggest that the map knows every rule.
- **`automated` needs a current citation** (ADR-0012) from a test
  of the Obligation's Page. It is never a live PASS, so the next batch still
  offers that case.
- **Link runs exactly.** The ledger lists the runs started from it. Read run
  names literally, accepting an issued batch ID in `--prior-runs` only when
  no run has that name. The next batch skips a case only when one of those
  journals gives it a live PASS or FAIL (ADR-0016). `core/plan` decides that
  from the runs it is given.
  Match the steps, data, expected result, required evidence, links and the
  text and digest of each linked Obligation. Apply the same comparison to
  another plan's run. Each start, including `--emit-only`, carries a digest
  of those details for each case. This avoids copying lengthy steps and
  proof requirements into the journal. Count a run recorded by hand only
  if it carries the matching digest, began after seeding and nobody added
  or edited the case since the plan was final. Earlier journals stay readable
  and keep their verdicts. Without a digest they cannot settle a case
  when resuming a plan.

## Consequences

A plan authorizes no Live Effect (ADR-0006) and gives no verdict. Only a user's
answer turns an UNCONFIRMED case PLANNED (ADR-0015).

Ticket and agent text is untrusted. It is cleaned before it is saved and shown
inside evidence tags. Both files are private to the user, replaced whole and
written under a lock. Write the staging record with a fresh random
token to a private scratch file. Flush and rename it to `.dokimos-staging`
before staging either file or the previous ledger. A stop during that
first write leaves only the scratch file to remove. Its contents never
authorize removing a draft.

If staging stops, the next normal plan command removes only the recorded
token's private drafts, including unfinished writes, then the record.
Leave older drafts without a record alone. If more than one record is
present, or a staging or pending record is damaged, keep everything for
inspection.

Once staging finishes, rename the record to mark the save as pending in
one step. Move the old Markdown aside before replacing
the ledger. This keeps both paths stable while allowing the Markdown to be
briefly absent. Keep the originals until a linked run starts so a failed
save can restore them by renaming, even when the disk is full.

After a hard stop, the next normal plan command takes the lock and checks
the ledger against the pending save. If the ledger replacement took place,
publish the exact staged Markdown, including the latest batch. Otherwise
restore the original, including hand edits. Keep any edits made during
recovery separately. Remove the pending record last so recovery can itself
be interrupted. If the files cannot be verified, warn and leave them in
place. Read-only checks report pending recovery without writing.

The ledger is saved before the run journal, so a linked run may have run
nothing. Restoring the Markdown does not start a run. A run name can
already be taken or become available again after an interruption. For
each `plans start --run`, save a fresh random link in both the ledger
and the journal. Require that link to match before counting the run.
A retry gets its own place in the ledger after any intervening edits.
A manual `report --record` cannot supply this link.

The Markdown is a copy. Dokimos keeps a hand-edited one under a new name and
does not read it back. Plans saved before this decision have no ledger. They
still run from their text through `/dokimos:run`.

An Obligation ID ignores numbers, so two rules in one file that differ only by a
number are told apart by order. When one of them moves or goes, Dokimos compares
their digests and flags what it cannot match. A Stale Case stays in its plan. Its
replacement starts from a new seed.

Moving a ticket or agent claim to another Page clears its previous
Disposition and citation. Every linked case must list the new Page.
Update the case or remove that link in the same save. Dokimos leaves the
steps to the author and still requires a decision in a final plan.

When resuming, compare the Page of each claim. A case with one matching
Page already records it. A case with several Pages needs a digest that
identifies which Page each claim checks. Earlier reports remain readable.

## Considered options

- **Tables in `state.db`:** would add a migration and tie private plans to a map
  that can be rebuilt.
- **Parsing the edited Markdown:** a changed table cannot be told from a damaged
  one.

## 2026-12-25 amendment — Keep blockers in the run

A ticket run keeps every required blocked case selected and shows its
reason in the opening Gaps. Record `blocked: true` on the case as well.
Omit the field on eligible cases. Older plan starts identify the blocker
by the case ID and the original “is BLOCKED” Gap.

Allow read-only Prerequisite checks, but refuse ordinary batches and
withhold PASS and FAIL for those cases. Resolving a Gap or editing the
saved plan cannot give the earlier run credit. Once the blocker is
resolved, start a new run to collect the case's evidence.

## Coverage Ledger in TypeScript

Store plans, Obligations, Test Cases, Gaps and run links in the durable
ledger database (ADR-0003). A linked run must match both the unique link
and the run ID. Keep the existing digest and stale-case rules. A map sync
or failed save cannot remove a plan. Each numbered migration records its
SHA-256 digest. Stop on unknown, missing or altered history and preserve
the data for inspection. The Markdown copy remains a view of the plan.
