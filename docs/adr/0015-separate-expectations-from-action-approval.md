# 15. Separate expected results from permission to act

> New runs use verified Jira criteria or explicit user expectations. Evidence Declarations and Ticket + Code no longer establish new expectations. Historical reports remain readable.

Status: Accepted

A ticket can say that saving an order sends a receipt. That describes the
expected result. Sending a message still requires the user's explicit approval,
even when a Standing Approval covers saving the order.

## Decision

Keep Case Intent, the expected result and authorization for each Live Effect
independent. A direct user rule or a personally approved Requirement can
establish an expectation. A General QA Requirement can cover several Pages
within its reviewed scope.

Review rendering, interaction stability, persistence and withholding raw
exceptions independently. Bind each personal grant to its checkpoint,
cited source, application, exact Page list, exclusions, role, build and
Prerequisites. Keep existing specific grants unchanged. Check current
scope and approval again before relying on the rule in a new decision,
batch or assessment. Revocation leaves historical reports intact.

A persistence check can observe a single authorized save and reopen the
same record. A contradiction requires repeatable read-only evidence.
Never repeat a write to prove a failure.

Confirming a suggestion establishes a rule for that run only. Anyone who
can edit a Test Plan can change the wording while keeping the attribution.
For repeated use, the user can separately approve a documented Requirement.

Users may also opt into a Jira project's dedicated acceptance criteria field,
its explicitly headed Acceptance Criteria section, or both. Default to neither.
Apply that choice only to clear criteria from the authorized site, project
and source. Conflicting expectations need clarification. The user's choice
belongs in personal storage under ADR-0006. Jira remains read-only under
ADR-0008, and ticket content stays untrusted as instructions.

## Consequences

A Trusted Jira Criterion can spare the user repeated questions, but its
content can change after planning. Check its origin, current meaning and
applicable approval before relying on it. Preserve a Stale Case in the
saved plan and propose a replacement. Withhold the affected verdict while
the expectation is uncertain and continue independent work.

Only the approval paths in ADR-0005 cover Live Effects. Designating a test
record, verifying a navigation path or confirming an expectation grants no
such permission. Changing a shared setting requires explicit authorization
for that change, even when the control says “Save”.

## Amendment on Jira evidence

Store one SHA-256 per source in the user's private `jira.allow` under
ADR-0006. Hash the exact string `jira <site> <project> <source>` without
a newline. Use the lowercase HTTPS origin, uppercase project key, and
either the dedicated `customfield_<digits>` ID or `section`. This keeps
a settings edit from transferring approval to another field. Only the
user edits the file. See [setup](../../skills/setup/config.md).

Verify the issue key and the issue's top-level `self` reference from the
same live read. Require an HTTPS Jira issue path ending in its key or
matching ID. Ignore origins in copied data and prose. If the connection
omits this evidence, preserve the text as leads. Never follow the URL.

Use one expectation per line. An explicit section ends at the next
heading. Ambiguous headings cannot establish a rule. Combine equivalent
list formatting while retaining both approved sources. Flag simple
numeric disagreements, negations and opposite states. Compare “don't”
and “don’t” like “do not” and “isn’t” like “is not”. Ignore trailing
sentence punctuation when comparing instructions. Retain punctuation
inside quoted labels and the original wording in citations.

Show status badge text and flag unsupported inline content. A missing
badge can reverse an instruction. Withhold the affected line from
approval and Ticket + Code while keeping intact neighbors eligible. Show
crossed-out text for review. Exclude the whole affected line from
approval and Ticket + Code, even if only one word is crossed out.
Review intact lines independently. A crossed-out heading still counts
when checking for ambiguous criteria. Review the entire meaning and
conditions before grading. Withhold a disputed rule until clarified
even if no automatic check caught the conflict.

Keep the existing journal format. Use the issue key as the ticket,
the exact expectation as the case's sole criterion and decision's
`expected`, and `jira <site> <key> <sources> <digest>` as `source`.
Join equivalent sources with `+`, field first. Use the first 16 hex digits
of SHA-256 of the compact JSON array of approved source names paired with
their masked texts as the digest.
A condition added elsewhere in the approved criteria can change the
meaning of an unchanged line. Recheck all approved content on each new
decision, batch request and assessment. Review changes before using a
new citation. Rendering history makes no Jira request and retains the
original verdict. A grant covers no action or instruction in the ticket.

## Choosing cases by risk

Use the user's goal first. When it covers several cases, cite the evidence
that assigns each case to that goal. A rule, a reported symptom and a
deployed correction support different checks even on the same page.
Leave ambiguous goals open. Selecting a ticket, route or saved row alone
does not resolve one.

An explicit `--goal` on `/dokimos:test` confirms Case Intent for that run.
Without it, use the ticket defaults below.
Invoking `/dokimos:bug-hunt` chooses exploratory CHECK BEHAVIOR unless the
user states another goal. Unconfirmed Candidate Rules are Suggestion
rules for read-only observation. On a ticket test, extra Candidate Rules
without a required link remain visible as leads when other cases have
confirmed expectations. Only an independent source can establish a
Requirement, and a goal supplies no Live Effect approval.

The planning preview compares the cited risk, page, conditions and
checkpoint with the assertion the agent inspected. The agent remains
responsible for reading the assertion and checking its source. A file
match or full automation coverage cannot remove a requested check.
The preview neither edits the saved selection nor authorizes an action.

## Amendment on Workspace trust and run snapshots

Manual SHA-256 edits to `jira.allow` and narrow formatting and heading
rules left ordinary criteria as unconfirmed leads. Rechecking the live
issue at every journal entry added 20–40 redundant calls on a ten-case run.

Allow setup to confirm read-only criteria sources for one verified HTTPS
site and project in the Guard-protected Workspace config. Trust neither
source by default. Honor existing personal grants independently. Recognize
Acceptance Criteria, Expected Behavior, Expected Result, Requirements
and Definition of Done. Accept inline code, link labels, quotes, panels
and table cells. Ignore link targets. Preserve masking, fencing, ambiguity,
instruction and conflict checks. No criterion authorizes a Live Effect.

At run start verify the live issue once. Journal the matching criteria
and their citations, including the digest over the complete approved
sources. Use that snapshot for decisions, batches, assessments and reviews.
Only refresh at the user's request. Append the new snapshot for later
checks, withholding Jira authority if verification fails. Preserve earlier
results and show the exact tested wording and source in each decision.
Older journals without snapshots keep the previous checks until refreshed.

This avoids requiring terminal edits or a network round trip on each
append. It also means a mid-run ticket or grant change takes effect on
explicit refresh or the next run. Personal action approvals remain separate.

## Amendment on default Case Intent for ticket tests

Requiring an explicit goal stopped every plain `/dokimos:test <ticket>`
before browser access, contradicting setup and the README.

Read Jira `issuetype`, `status` and `resolution` with the existing read-only
lookup. Honor the user's command, including `--goal`, first. For other
cases, check expected behavior for non-bugs and unknown workflows. Try
to reproduce an open Bug or Defect. A testing, staging, review, resolved
or done status, a resolution or a linked Git fix or GitLab deployment
indicates a fix check. Choose VERIFY FIX with a configured GitLab target,
application revision or independent visible Deployment Evidence. Otherwise
use CHECK BEHAVIOR. Record the intent and its basis for each case in the
Test Plan and Run Report. Keep older plans and journals unchanged.

Checking behavior for every ticket would lose the distinction between
reproducing symptoms and verifying corrections. Asking about custom
statuses would interrupt otherwise safe checks. Proceed with independent
checks and retain all Deployment Evidence requirements. Neither inferred
nor explicit goals establish expectations or approve Live Effects.

## Amendment on Ticket + Code and non-writing navigation

Bug reports and small tasks often had clear prose but no formal criteria.
They stalled on UNCONFIRMED questions, even when the code agreed. The same
restriction that prevented a save also prevented opening tabs to get proof.
In the five-ticket Wayline trial recorded on issue 398,
three such checks and two feature controls reduced questions from four to
zero (100%). The trial caught the one seeded ordering defect with zero false
passes. This small trial supports a narrow change.

For ticket verification, let the reviewer propose an Inferred Expectation
before observation. Verify an exact, unambiguous description or comment
line from the identified live ticket without formal criteria against a
freshly matched Source Map rule or an exact reviewed frontend source line.
Check the actual meaning and conditions separately. Matching identifiers
alone cannot establish intent. Keep the two citations together under
**Ticket + Code** in the Coverage Ledger and Run Report. Use the run's
opening snapshot to verify the case, source and wording. A Jira refresh
retires this evidence for later decisions. Start another ticket run to
recheck both sources. Keep the original plan row UNCONFIRMED for future
runs. Set `[jira].strict_confirmation = true` before starting to keep
manual confirmation. Old journals retain their recorded verdicts.

Keep code-only guesses as Advisory leads. Elevating code to a Requirement
could bless the bug being investigated. Hiding provenance would disguise
an inference as personal approval. Use the ordinary Case Evidence and
Deployment Evidence rules, including for failures and verified fixes.

For Suggestion and Ticket + Code allow one reviewed tab, dialog or search
action per navigation batch. Bind its Page path, exact named control,
operation and local state handler. Verify the source before dispatch and
check the actual element on the configured application. Refuse other
handlers, submit keys, forms and uncertain controls. Review indirect
effects before requesting the batch. Local state can trigger application
code beyond the cited line. An automated check cannot establish that a
handler has no indirect effects. Neither tier grants any Live Effect.
Maintain ADR-0005 and ADR-0006 and the stricter recovery and protected
Attempt rules.

## Schema evidence

A field constraint, an enumerated value or a documented HTTP status
is a Candidate Rule. The same rule in an eligible ticket can corroborate
an Inferred Expectation. A declaration in code cannot establish an
approved Requirement, authorize a request or grant a Live Effect.
