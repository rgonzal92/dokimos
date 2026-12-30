# 16. Derive reports and verdicts from structured Case Evidence

> This describes the evolution of journal grading. Current measurements for layout shifts, long tasks and pixel change are observational. New screenshot evidence records its digest and verdicts require passive counts.

Status: Accepted

Ticket verification and exploratory testing both need to explain what ran,
what the browser showed and why each verdict follows. Independently editing
the narrative, counts and verdicts lets them disagree after an interruption
or a later successful check.

## Decision

Keep one private, append-only record of decisions and observations per run.
For each Attempt, record the Test Case, expectation and source, verified
conditions, revision, checkpoint, timing, actual result and passive error
counts. Record interpretations separately so a reader can tell which
conclusions required judgment.

Capture the first and final successes, distinct states and each failure
or unexpected state when safe. For identical intermediate successes, keep
the structured observations. Every PASS or FAIL needs a decisive screenshot
from that case. Visual claims need images showing the specific behavior.
Never repeat an action to replace missing evidence.

Derive the Run Report, totals and verdicts from that record. Preserve the
original failure when later evidence arrives. If the user confirms an
expectation after a safe read-only check, grade that observation only when
it directly answers the confirmed expectation in the same run, Dokimos
build, application revision and verified conditions. Previous runs provide
leads only.

If a deployment changes mid-run, keep each observation tied to its original
revision. A completed check can still count in that run only with evidence
that every component and condition it depended on remains unchanged. This
avoids repeating unaffected checks while keeping uncertainty visible.

## Consequences

Only `/dokimos:test` assesses the current Ticket Scope and issues a ticket
verdict. A saved Test Plan can be edited or become outdated. A standalone
`/dokimos:run` therefore grades only its Execution Scope, even when every
row runs. Record that scope before testing. For a linked ticket, report
“Not reassessed” and leave earlier verdicts in their original reports.

Count each Test Case once. A confirmed in-scope failure gives FAIL even
after a successful retry on the same revision. A new deployment can earn
PASS in the same run when Deployment Evidence links it to the correction,
fresh Case Evidence verifies the fix and every other required check passes.
Show both the original failure and the verified correction.

A ticket PASS requires at least one eligible check, passing evidence for
every required check and no unresolved required Gaps. If neither PASS nor FAIL is
established, the ticket is BLOCKED. An Exclusion needs evidence and adds
no coverage. A Hunt Result describes only the exploration performed.

Starting with 0.1.78, a run can label an opening Gap as an advisory about
mapping, automation or a tentative lead outside the requested behavior.
The journal keeps its text and position. An advisory grants no credit,
cannot resolve a question or observation and cannot remove a declared
page or criterion. Older and unclassified gaps still block. Classify at
the start so later results cannot change the scope to earn a pass.

One Finding can explain multiple failed Test Cases. A focused recheck can
pass while that Finding remains active because other affected behaviors
still need verification. Keep the evidence for each behavior and require
fresh verification of all distinct behaviors before marking the Finding
VERIFIED FIXED. A confirmed recurrence in any one of them reopens it.

An interruption or missing evidence cannot narrow the original scope or
trigger an automatic replay. Maintaining a structured record lets us
rebuild consistent reports without browser access or changes to Finding
Status. Existing reports remain readable without regrading them.

## Amendment on interrupted read-only checks

A failed read can leave the result unknown even when no Live Effect was
possible. For read-only batches, the browser records `preflight` when it
rejects the request before starting any step, including before browser
launch. The amendment on refused batches extends this to writes.
With a healthy browser and a saved screenshot, it records
`wait_timeout` for a readiness timeout or a wait that matches several
elements, or `cropped` when a completed check or wait cannot show the
whole target. None can establish a verdict.
A cropped comparison can use separate read-only checkpoints in the new
Attempt without repeating its trigger.

Keep the same record alias. Start a new read-only Attempt with a fresh
batch ID and collect new Case Evidence. A successful read permits a later
Attempt to proceed under its own authorization. A missing observation,
an uncertain action or a skipped write still locks the record, unless the
whole batch was refused (see the amendment on refused batches). Older
execution errors lack this distinction and stay locked.

An assertion mismatch partway through ordinary checks and waits can
leave later reads unexecuted. The browser records `partial_check_failed`
only when the entire batch consists of those two operations, the failure
image was saved and passive activity is clean. The failed Attempt remains
blocked. A demonstrated targeting or formatting error can be checked in
a fresh read-only Attempt. Keep the original assertion and failure image.
Older partial mismatches and batches containing even a skipped action
remain locked.

## Amendment on transitions

Set `transition` to true when recording a Test Case that compares a
starting state with a later state. Require separate screenshots before
and after the change, both in the same Attempt. Begin with a read-only
check or wait and keep the same record alias throughout. A reviewer must
still verify that the images show both states. Older journals omit the
flag and retain their original evidence rules.

## Amendment on reset activity and comparisons

A local browser reset with unassigned activity prints a random `reset_id`
of 16 lowercase hexadecimal characters beside its counts. A new review with
counts must use that ID once per run. The report command checks the format
and prior use of the ID. The reviewer checks the counts against the reply.
Two resets can have identical counts. Matching counts alone cannot identify
a duplicate or explain a Gap. Batch observations already contain their
counts, and Shared Browser prior activity stays separate. Older reviews
without an ID remain readable with their original Gaps. Never rewrite them
or infer an ID from the counts.

Keep every observation used for one verdict within the same Test Case,
Attempt, record alias, Dokimos build and application revision. Dokimos sets
`require_same_record` on every new assessment. Without this marker, older
assessments keep the original rule that only transitions require a single
alias. A reviewer must verify that the images show every required row of
each compared table.

## Binding new checks to the live application

Dokimos stamps the start of each new journal. Earlier reports retain
their original evidence rules. A fix check needs a correction linked
to the component running in this environment. Recheck that link when
issuing a batch, at browser execution and when grading its observations.
Keep the application revision separate from the Dokimos build.

For dependent actions, bind the observed conditions to the current
Snapshot, document and selected record. Recheck the public markers in
the browser before acting. A session or Agency mismatch stops the run.
An unavailable record or flag blocks the checks that depend on it.
Preserve the original screenshot whenever evidence is captured. Keep
live values out of reusable selection rules.

## Resuming checks after a deployment

Store each component's deployed revision and source of confirmation with
the run. The browser records the actual component set used by a check.
On a change or resume, keep credit only when every relevant revision
and condition is confirmed unchanged. An omitted dependency keeps the
check open. Never automatically repeat a write.

Keep failures on the revision where they occurred, even after another
attempt succeeds. A correction needs new evidence on a changed revision,
under the original conditions and at the same checkpoint. A rollback
brings back the original failure. Collecting prerequisites and preparing
records earn no case credit.

## Intermittent checks

For a predictable, independent read, record the expected frequency,
impact, trigger, isolation test, stop rule and required sample count
before observing results. Use one local call with a new Attempt and batch
for each observed generation. Verify the live revision and sequence
number at the checkpoint. A stale sample or automation timeout cannot
prove a defect or a fix. Treat a confirmed recurrence as a failure even
when earlier observations were clean.

Keep separate observations for every sample. When a nonvisual check
has the same result and state, retain the first and final original
images. Keep the preceding clean image when a run stops early, plus
the distinct states and any failure images that are safe to capture.
Visual checks keep every capture.

## Amendment on corrections

An opening question or gap is identified by its list and position in the run.
A verified observation can answer only an explicitly designated observation
for that case. The required role and Agency need an applicable rule or an
explicit current answer. The agent must check user attribution against the
conversation. The journal cannot authenticate a quoted answer. Resolving
an item never grants permission or changes case evidence.

Append a correction against the current resolution entry under the journal
lock. Keep both records. Reopening a required condition pauses dependent
work pending an answer and fresh decision. A later answer must reference
the correction. Older text-only resolutions remain readable. Only an
unambiguous historical answer can be corrected this way.

## Verified visits and independent checks

An incidental visit is a prerequisite. Its typed record, current declared
route and example, top-level identity, visible deployment and destination
must agree before relying on arrival. A browser visit can replace the source
label on a route sample. In that case require a matching example from the
current indexed tests. Losing the source disables the shortcut while
preserving the ordinary browser history.
A visit never supplies a business verdict.

For two or three independent current user rules on one verified row,
the launcher records case bindings and check digests. Only the current
browser request supplies steps. Each case acquires a fresh batch and
commits its observation before the next decision. A digest confers no
authority. A stopped request cannot resume. This preserves independent
evidence, ordinary assessments, original images and the four-tool interface
without a new store or a saved action sequence.

## Amendment on refused batches

Outside a protected (`live`) Attempt, `preflight` now also covers batches
with writes. The browser records it only when it refused the request before
any step was sent, so nothing can have run and the record stays unlocked.
The next Attempt must still be read-only. A refused write is not counted as
a write when a later revision is checked. Protected Attempts, partly
completed batches and any step that may have been sent still lock the record.

## Amendment on zero-write recovery and fault isolation (2026-12-22)

`preflight` also covers zero-step pre-dispatch refusals on protected (`live`)
Attempts outside shared display settings (`live.prepare.shared` keeps its
strict lock per ADR-0005), because `_admit` runs `verify_session` as a separate
`safety` failure and never sends any step on a preflight refusal. A non-shared `Preparation`
rejected in `preflight` with zero completed steps leaves no uncertain change or
outstanding cleanup. Because nothing ran, `preflight` unlocks the record for a
new Attempt without requiring an extra read-only Attempt first (while still
preserving the failed Attempt as blocked and honoring any earlier unresolved
read-recovery error).

Strictly read-only batches (`goto`, `wait`, `check`, `scroll`, `field_state`)
whose non-auth, non-safety, non-prerequisite, non-storage failure occurs after
step 1, lacks a screenshot on `wait_timeout` or `cropped`, or hits a
verified-valid `LOCAL_401` now record `read_interrupted` instead of `execution`.
The Attempt stays blocked with its diagnostics visible and requires a fresh
read-only Attempt before acting. Inconclusive 401 checks (`UNVERIFIED_401`) now
record `safety` and stop the run, while `LOCAL_401` on any write batch stays
`execution` (locked).

Execution fault isolation narrows stops to the affected scope:
- `safety` stops the whole run immediately.
- `environment` stops the whole run after three consecutive distinct cases with
  the same cause.
- `unknown` blocks only its own case (still permitting reclassification on the
  active Attempt) and stops the whole run only when a trailing consecutive
  streak spans three or more distinct Pages (or three cases without Pages).
- `automation` tracks consecutive distinct cases with `(automation, cause)` per
  Page, reset by an intervening PASS or confirmed FAIL on that Page; hitting
  three blocks further decisions whose Pages intersect the blocked Page while
  unrelated Pages finish.
- `Review` is refused only during an active whole-run stop, not after an
  isolated `unknown` or page-local `automation` fault.

## Amendment on console activity from opening a page (2026-12-23)

An application can log a console error on every page load. When nothing on the
page explains it, no independent check can, so each run stayed blocked although
every case passed. A user can now accept such `console` entries, one per
review. The batch must belong to a `Prerequisite` Attempt, start with `goto`
and complete or stop at `wait_timeout`, which only a read can record. The
review keeps the user's exact words in `reference`. The activity and the review
stay in the report, and a correction reopens the entry.

Dokimos never accepts an entry by itself, because the error may be a real
defect. The journal cannot authenticate the quoted words, as with any user
answer. An error from earlier work can still arrive during a later `goto`, so
the user should read the message first. User words clear nothing in tested
Attempts, Preparation, verified visits or other stopped batches, and never
clear incomplete requests or another kind. A user review without `reference`
remains an acknowledgement. Earlier versions refused this form, so no older
report changes its result.

## Amendment on entries recorded together (2026-12-23)

One report command can now record a decision with its first batch, or several
independent reviews. Dokimos holds the run's write lock, checks each entry as
if the ones before it were saved, then saves all of them or none. A pair makes
one live check of its approved source (ADR-0015). A decision recorded alone
still becomes a Gap when that check fails. In a pair the refusal saves neither
entry and issues no batch ID. Assessment still checks the source again.

A group is one journal line, `[run,[entry,entry]]`, in place of `[run,entry]`.
Two lines could be cut between them by a crash and leave a decision that looks
complete. One cut line is an unfinished entry, which already stops the run. Each
entry keeps its own number in the report, so entry numbers and line numbers can
differ. Batch IDs stay single-use, and every replay rule applies unchanged.
A correction cites an earlier entry by number, so it is always recorded alone.

Single entries keep their exact bytes, and older journals read as before. An
older Dokimos refuses a journal that holds a group instead of misreading it.

## Amendment on Approved Startup Notices (2026-12-23)

Users may personally approve a known startup notice across runs by adding its
digest to owner-only `console.allow` (0600) in personal storage (ADR-0006).
Dokimos reads the file without following links. Missing or unsafe files
approve nothing, and the Guard asks before any change to an approval file.

Only an application document loaded by an explicit `goto` can contribute an
Approved Startup Notice. A batch that starts with another operation or moves
past navigation and its wait or check steps cannot approve later errors.
Sign-in, another application, and background console activity remain
unapproved. The browser owner hashes the page and logging origins, the
script URL without its query or fragment, and the complete console text with
its argument boundaries. A truncated or ambiguous message cannot be approved.
Only a redacted preview and digest enter the journal.

Exact matches are recorded as Notes. Other console errors and every other
activity kind retain their existing rules. The report shows redacted previews
and a digest-only command for eligible, unresolved notices. The user can
inspect the original notice privately in the browser before running that
command. An approval applies to later observations only. The existing
per-run user review remains available for eligible Prerequisite activity.

## Amendment on GitLab Deployment Evidence

For GitLab targets configured under [ADR-0019](0019-read-gitlab-versions-at-run-start.md),
the opening entry stores history versions and names components with a
missing version. When cases name their components, the start and its opening
deployment are saved together and share one copy of the versions. A later
deployment entry records updates or user-confirmed versions. An ordinary
Current check can grade PASS or FAIL when its opening GitLab version is
unavailable, with Application revision unrecorded on the report and a
Deployment Gap. This gap documents the
version uncertainty independently of the behavior result. A later
correction cannot rely on a failure with an unrecorded version.

VERIFY FIX still requires a known running version and a correction
linked to each affected component by GitLab or explicitly confirmed by
the user. Keep the case BLOCKED without that proof. General QA Requirement
build pinning and Live Effect authority follow their existing rules.


## Amendment on clean admission refusals

Under the run journal lock, validate the request and let the browser check
whether it can be sent before saving Began. An argument error, missing Ref
or ambiguous target that admission refuses on a healthy page leaves the
batch and Attempt unchanged. Correct that request using the same batch ID.

Save Began before dispatch. Keep Began, the Observation and any
required safety Fault for a safety or sign-in stop, an unhealthy page, or
a refusal with activity such as a popup or download. Preserve available
diagnostics on those recorded refusals. Keep the recorded recovery rules
for refusals after admission, shared Preparation, and stops in automatically
issued grouped checks or intermittent samples. An exception during admission
with no confirmed clean refusal also keeps the Began lock. Earlier journal
entries retain their meaning and their batch IDs cannot be reused.

## 2026-12-23 amendment — Workspace application revision

A Workspace can opt in with a known, non-sensitive `[app].revision`. Dokimos
copies it to `Start.configured_revision` at run start and omits the field
when empty. Replay uses the recorded value without consulting current
settings. Older journals retain their existing behavior.

Where component Deployment Evidence does not apply, a batch matching this
revision is recorded with `revision_source="config"`. It can run and grade
VERIFY FIX without per-run confirmation, `decision.deployment`, or
`decision.deployment_fix`. The Run Report identifies this source without
blocking PASS. The revision must differ from the Dokimos build, and any
decision revision must agree.

Superseding a FAIL or verifying a Finding still requires a different known
application revision with the same conditions, checkpoint and record.
Configured evidence supplies the new revision without a separate fix link.
Component evidence keeps precedence as described in
[ADR-0019](0019-read-gitlab-versions-at-run-start.md).

## 2026-12-23 amendment — Prerequisite incomplete requests and map-limit advisories

Seeded Source Map analysis limits that describe map-wide or traversal boundaries
(unresolved configured aliases, helpers exceeding the caller limit, guards with
no effect found, and workspace-wide sync warning counts) are classified as
`advisory="mapping"` when seeding a Coverage Ledger. They remain visible in the
report without blocking PASS. Missing or offline sources, unresolved ticket
routes, unverified page declarations, uncovered criteria, and blocked cases
remain blocking Gaps.

A user may accept an `incomplete_requests` entry from opening a page in a
`Prerequisite` batch that starts with `goto` and completes or stops at
`wait_timeout`, under the same single-entry review rule as `console` (with the
user's exact words in `reference`, kept visible in the report, and reopenable by
correction). Tested Attempts, `Preparation`, verified visits,
`graphql_incomplete`, and other activity kinds retain their existing rules.

## 2026-12-23 amendment — Opt-in private raw console log

Journal events, rendered Run Reports, `debrief`, and MCP replies keep
only the redacted preview and digest. A Workspace may opt in with
`[browser] keep_raw_console = true` in `.dokimos/config.toml` to record bounded
raw console error text and script location from allowed, non-sign-in,
non-expired pages in a separate owner-only file
`.dokimos/runs/<run>/console-raw.jsonl` (mode 0600, no symlinks).

Each raw entry records the batch ID, index, kind, timestamp, phase, message
type, bounded raw text, script URL, line, column, and notice digest when
present. `Observation.raw_console` records that raw entries were saved for that
batch so the rendered report shows a private pointer without reading or printing
raw text. The Guard denies agent reads of `console-raw.jsonl` so raw page
console text stays human-only and never enters agent context. Saving raw entries
is best-effort and never blocks or drops an `Observation` or safety `Fault`.

## 2026-12-24 amendment — Grade the browser scope of a ticket

Source Map limits blocked all nine Wayline tickets before the first browser
step. Settled Outside-Browser Checks and Exclusions also appeared as uncovered
criteria or Pages, even though a browser Test Case cannot cover them.

Seed dynamic controls or unsafe identities, omitted keyword matches, shared
dependency fan-out, path depth and omitted parent inputs as mapping Advisories.
Do the same for inventory overflow only when every dropped Obligation is a
display. Missing rules, offline repositories, unresolved Page routes and other
dropped Obligations still block. Ignore API paths and file names in ticket
route hints.

Leave settled Outside-Browser Checks and Exclusions out of browser criteria
and Pages. Show both in the Run Report and count remaining Outside-Browser
Checks beside a passing ticket verdict. Keeping the ticket permanently blocked
would obscure a successful browser check. Omitting the count would make it
easy to mistake that success for proof of the remaining work.

New starts can carry an optional `outside_browser` list. Existing journals
keep their recorded scope and need no migration.

## 2026-12-24 amendment — Recover abandoned starts

A writer marks the run active before saving its first entry. If it stops
there, the empty journal cannot have authorized a browser batch. Finishing
the run or checking an unrecorded action can release that marker while
holding both the Workspace and journal locks. Keep the journal and reserve
its run ID. Even one saved byte rules out this recovery. A partial entry
still blocks the action and must never be replayed.

## 2026-12-24 amendment — Check saved screenshots when grading

A file can still exist after losing part of its image. When grading a run,
resuming a plan or linking a Finding, check each required PNG's header,
chunk lengths, checksums, compressed stream and end marker. Reject unknown
critical chunks and require consecutive image data chunks. Only RGB images
with or without alpha may include a palette. Allow one before the image
data with 1 to 256 complete RGB entries. Accept only
non-interlaced grayscale or RGB browser screenshots, with or without an
alpha channel. Require exactly the rows and bytes per row declared by
the header and a valid filter byte for each row. Read at most 64 MiB per
image and stop at 16,384 chunks or 256 MiB of expanded data. Keep the
existing 64 MiB total limit when hashing a Finding's evidence.

An unavailable or damaged screenshot leaves the Attempt BLOCKED. Keep the
case eligible for the next batch without replaying any action. These checks
cannot establish what the image shows. Reviewers still verify the claim.

A contradiction that otherwise establishes FAIL remains unresolved if a
required screenshot is damaged or missing. A successful retry cannot earn
PASS while that proof is unavailable. With no other confirmed failure on
the current revision, the case stays BLOCKED. Restoring the image restores
the original failure and the usual rules for verifying a correction.

## 2026-12-25 amendment — Match the decisive Page

For a Test Case naming one Page, the final observation that supports PASS
or FAIL must show that Page. A screenshot of the basket cannot prove the
checkout total. Compare the recorded route using the plan's Page names,
including application prefixes and named ID parameters. Missing or
mismatched routes leave the case BLOCKED, including Ticket + Code checks.

Earlier observations may show other Pages. Transitions still need both
screenshots. Cases declaring multiple Pages keep their existing evidence
rules, as do the stricter General QA checks. Reading a journal applies the
same checks without changing its saved entries.

Count distinct Pages in report scope and when checking decisive evidence.
For example, `/orders/:order/` and `/orders/:id` name one Page. Listing both
cannot excuse evidence from a different Page. Literal path segments and
optional parameters remain distinct. Keep the original names in the journal.

## Run history in the TypeScript ledger

Keep runs and their ordered events in the private ledger database described
in ADR-0003. A run ID and event number identify one immutable event.
Reject updates, deletes and replacement of an existing event. A correction
gets a new event. A group of related writes commits in one transaction.
Preserve the original journal and its meaning during migration. Importing
history cannot issue a batch, authorize an action or replay a request.

## Journal storage in 0.2.3

Append events to the ledger in sequence. At dispatch, check the latest
batch and commit Began before the browser acts. Only the owner of the live
page records its observation. A client disconnect cannot make that batch
available again. Render the report from committed records. Imported
runs remain sealed and may carry a separate outstanding finish marker.

## Visual comparisons for transitions

When a transition Attempt records another screenshot, compare it with
the initial read-only checkpoint in that Attempt. Keep all three images
in the private run directory. Validate the two original PNGs before
decoding either with pngjs. Bound the combined RGBA buffers to 256 MiB.
Record a Gap for a size mismatch or an unsafe comparison. Never stretch,
crop or overwrite a checkpoint to make the dimensions agree.

Use pixelmatch at threshold 0.1. Store the count, total, bounding
rectangle, relative diff path and image digests on the Observation.
Coordinates start at the top left and use pixels. A zero count has no
rectangle. A match requires a positive count, the same saved images and
the usual review of both states. A visual change alone grants no verdict.
An unchanged image can still support a reviewed contradiction.

Migration 004 leaves earlier entries intact. A transition match with no
saved comparison stays BLOCKED when regraded. Preserve the journal and
never replay a recorded action to fill a gap.

## Playwright Drafts in 0.2.6

A browser observation may include up to 20 ordered operations with public
route patterns, locator identities and fingerprints, supported checks and
navigation keys. Never copy form values. Omit the sequence if any step lacks
proof or it cannot fit. Export reads an assessed attempt or a Finding's linked
batch and rechecks the current browser locator, including every frame. Decline
partial, stale and historical attempts without this evidence. Drafts start
skipped because even a verified click could have a live effect.

## Explicit Stability Checks in 0.2.7

Keep a Stability Check on its original browser observation. The batch flag
records the request even if observation fails. Validate the bounded counters,
score, duration, role hints and Gap reason before saving or grading. Leave
earlier attempts and ordinary batches unchanged.

For an otherwise decisive Render or Interact attempt, an unexpected shift
score above 0.1 or a longest task above 500 ms establishes FAIL. A later
clean read cannot cancel that observation. An omitted frame or a paint
timeout leaves a Gap. Keep violations already measured in the covered
frames. Missing, changed, timed out and truncated measurements cannot
establish a match.

Preserve the approved scope, live conditions, successful final read and
screenshot requirements. A measured breach supplies its own evidence.
A separate visual contradiction still requires two independent images.
Include the sequence of measured operations in the evidence used to
verify a correction. Do not export a test that drops a Stability Check.

## Amendment on planning and acting in one call (0.2.15)

Requesting a batch through the launcher before every browser call cost one more
call per round. `browser_act` now takes the batch, or a decision with its first
batch, as `plan`. The browser admits the call first. Then the plan and Began
are saved in one transaction before the first step, so a refusal saves nothing
and an interruption still finds Began. The batch records the `snapshot_id` that
authorized it (ADR-0004). Safety stops keep the plan, Began, Observation and
Fault. The Passive Monitor starts a batch only once its call is admitted, so
activity seen before or during a refusal stays with the next batch as
unassigned. The report command still accepts a batch for older callers.

The 0.2 rewrite had recorded every clean refusal as `preflight` and spent its
batch. This restores the earlier decision on clean admission refusals.

A stop partway through used to lock the record even when the stopped step was
never sent. The browser now marks the moment before each gesture:

- `halted` means that earlier steps finished and the next was refused before
  that moment. The same Attempt can continue. The halted batch keeps its
  screenshot and earns credit only when a later batch completes the check.
- A wait or check that could not finish after actions records `wait_timeout` or
  `read_interrupted`. A new Attempt must read before it acts.
- A step that failed after that moment stays uncertain and locks the record.

## Amendment on the Start Check, held cases and text-first grading (0.2.19)

Every run spent a round on verifying the account, role and Agency by eye. An
optional `[start_check]` names where the application shows them. The first
planned call on a blank page opens that page, compares the visible labels and
appends a `session` entry with its own counts. A match continues with the plan in
the same call. A mismatch saves no plan. Until a check matches in this browser
session, every planned call compares again. A new client of a Shared Browser starts
over. Until then only `Prerequisite` Attempts, which are read-only, may run. An
Attempt with any batch that ran before a match earns no verdict. The agent cannot
choose a role or Agency inside the stopped run. An exception for that was tried, and
it could save settings, strand protected cases and block later saves. It finishes the
run, makes the choice under the usual rules and starts a new run. Checking once
was not enough, because a resent call found a page that was no longer blank and ran
as the wrong role. Activity on the start page stays open in the report like activity
in a `Prerequisite` Attempt, except after a lost sign-in, because the page is opened
again.
Only visible text is read. Browser storage can hold tokens and can disagree with
the screen. The entry leaves the account label out, and `start` cannot name one.

A case that waits for approval is held as a whole. Its decision can store
`resume`, an address and setup steps with lasting targets. Dokimos refuses an
address that the application or the Source Map does not know, Refs, and private
record IDs. A pattern is stored only as a last resort and never opened. The first
batch after approval must begin with `goto` to that address, compared as the
browser would open it from the current page. Every `goto` with an unfilled
placeholder is refused before it is sent.

Requiring the agent to open every screenshot put private screen content into the
conversation and proved little when UI Checks already settled the claim. The
screenshot is still taken, hashed and required for every verdict. The assessment
now records whether the picture was opened. Unless it was, the final batch, and
the first one of a transition, must end with a UI Check that Dokimos ran. A
`visual` case or series always needs the picture and stays BLOCKED when its checked
control is covered. Assessments from earlier releases have no such field and keep their
verdicts.

## Amendment on unresolved activity across Attempts

In a scoped run, unexplained activity assigned to a Test Case blocks a
PASS for that case and the run. Keep confirmed failures, unrelated cases,
unassigned activity, Start Checks and older unscoped reports under their
existing rules. Starting another Attempt or acknowledging a signal cannot
clear it. Use the same case result for completion, opening observations and
deciding whether a result interrupts a sequence of faults.

One exception applies to a console warning on an otherwise passing read.
A later independently passing read can make it incidental. Both Attempts
must have matching rules, expectations, sources, conditions, checkpoints,
scope, record and known deployment on the same Dokimos build. Require
valid screenshots and complete read-only work in every batch. Exclude
faults, interrupted work, setup, protected actions, intermittent samples,
navigation approvals and required or special checks. Leave the original
warning and blocked assessment visible. Recheck the evidence when grading.

Apply the same structural checks to saved activity reviews as to new ones,
using the authority and evidence available at the review entry. An
unsupported review leaves a visible Gap. Keep the journal unchanged.

Recovery still permits an authorized fresh read after a recoverable stop.
Assigned HTTP errors on an interrupted read and unfinished requests on a
timed-out wait can still block credit. Preserve the user's narrow option
to accept eligible opening activity. When no permitted review can explain
a Gap, keep the run blocked and start a separately authorized run for new
credit. Never repeat an action whose effects are uncertain.

## Bind new Case Evidence to the captured PNG

A different valid PNG at the same path used to preserve a verdict. The
browser now hashes the masked bytes in memory and checks the private file
against those bytes. The fingerprint travels only with that action's
result and path. A safety stop that replaces the result drops its ordinary
picture. Refusals, stop pictures and tab pictures provide no Case Evidence.

For each new ordinary screenshot, including intermediate batches and
samples, record its SHA-256 as `screenshot_sha256`. A direct ledger
observation without a browser producer fingerprints the validated private
run file at recording. A live result with no matching capture cannot use
this fallback. Record `image_gap` when the original cannot be established
or its binding cannot fit. That Gap survives file repair. Omit optional
journey details or counted diagnostics before losing evidence. A batch
without an optional picture needs neither field.

Check both transition originals before comparing dimensions. Keep the
existing comparison fields and Gaps. Recheck each binding at grading and
again when hashing the original images for a Finding. A changed image
blocks the affected Attempt until the exact private original returns.
Preserve unresolved contradictions and independent Attempts.

Older entries without fingerprints retain their earlier validation rules,
including optional `last_clean` evidence. Leave saved entries and Finding
identity unchanged. Keep hashing the raw entries and original image digests
in order under the existing 64 MiB total limit. Grading checks the diff
file separately. These checks cannot detect a rewrite of the ledger itself.

## Amendment on persistence proof, expected HTTP denials, INCONCLUSIVE labels, and Jira drafts (0.2.47)

- **Persistence cases (`persistence: true`):** A standalone read-only check,
  a passive HTTP status, or a reload followed only by `wait` cannot earn PASS.
  Grading requires an interactive change, a subsequent `goto` or `reload`, and
  a final read-only observation that executes an explicit `check` on the same
  target and revision.
- **Expected HTTP denials (`expected_http: 401 | 403`):** Observed matching
  statuses are counted under `http_expected` separately from unexplained `http`
  errors; a case expecting a denial cannot earn PASS unless at least one
  matching `http_expected` response was recorded.
- **Report presentation and local Jira draft:** When a finished ticket run has
  zero failures, zero unattempted cases, and at least one blocked case whose
  latest attempt assessment is `uncertain` or non-decisive, reports display
  `Ticket verdict INCONCLUSIVE (stored: BLOCKED)` while keeping the stored
  verdict enum (`PASS | FAIL | BLOCKED`) unchanged for historical compatibility.
  Finished runs also publish a local, non-submitted `.dokimos/runs/<run>/jira-comment.md`
  derived from the same code-computed totals (`_summary.ts`). Concise report JSON
  omits `jira_comment_path` while a run remains open. Prior attempt failure reasons
  and original screenshot paths stay visible in both `report.md` and `jira-comment.md`
  after a later attempt recovers.
