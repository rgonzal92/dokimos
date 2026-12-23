# Private QA baseline

Run from the Dokimos checkout with a sibling `../dokimos-test-app` checkout
that includes the Phase 0 scenarios. Use clean revisions, `uv sync --locked`,
Wayline's installed npm dependencies and system Chromium. Keep output outside
both checkouts. Each collection requires a new directory.

```sh
base="$(mktemp -d "$HOME/qa.XXXXXXXX")"
uv run --no-sync python tests/qa.py source "$base/source"
# Start npm run dev in Wayline before this step
uv run --no-sync python tests/qa.py browser "$base/browser"
uv run --no-sync python tests/qa.py score "$base/browser"
```

Read `score.json` beside the raw observations and manifest. A fraction is
[numerator, denominator]. A zero denominator or null means unavailable.
Verdict counts are [expected, reported]. Timing distributions give sample
count and nearest-rank p50, p95 and p99. Web reads count audited read opens
in the synthetic fixture's web directory. The cold sample uses a fresh
database. Edits append a newline to a disposable panel. No timing gates apply.

The source run separates direct paths, shared candidates and Page discovery.
It limits control precision to the named controls in the answer key.
Existing Tests are scored by ticket and spec file. Context uses local copies
of the nine tickets. Offline Git and Jira substitutes exercise partial,
absent and misleading history, a shared aliased badge and clipped input.
The partial ticket requires Orders and Other. Only Orders changed, and
Invoices is a distractor because it also renders the badge.
Inspect drift and the raw Gap lines before accepting a new reference.

With a frozen `threshold_paths` key, `path` requires the complete Impact
explanation for the same symbol and Page, including every source location.
`threshold_trace` checks the corresponding Trace independently. Keep the
ten-Page preview separate. Review the sender and each reader against source
before changing the key. Older captures keep their original short paths.
`drift` compares against the original baseline. When the key includes
`known_missing`, inspect `changes` for individual lost or recovered matches
even when totals agree. Compare extra candidates separately.

Scripted rows record the attempted action and the observed Snapshot.
A completed script has no autonomous verdict. A timing or frame failure
can leave the last row incomplete. Rescore the folder to keep the prefix.
For the 1280 × 720 comparison check the third road in the lower table,
then check the selected Harbor Road difference and tracker count.
Download events do not verify file contents. Use Wayline's independent
Playwright export and module assertions for that.

## Planning benchmark, Tier 1

Score planning output offline in a few seconds, with no model, browser,
server or network. Wayline needs no running server and is only read.

```sh
uv run --no-sync python tests/qa.py plan "$base/plan"
```

The folder receives `plan.json` (the report) and `changes.json` (the
comparison). Without `--baseline` it compares with `tests/qa_baseline.json`,
frozen before the obligation inventory, coverage ledger and new extractors.
Use `--wayline PATH` for a practice app in another place. When the app is
absent the report says `WAYLINE SKIPPED` and compares the stress apps alone.

To judge one change, score the code before it, then after it.

```sh
uv run --no-sync python tests/qa.py plan "$base/before"
# Apply the change
uv run --no-sync python tests/qa.py plan "$base/after" --baseline "$base/before/plan.json"
```

Read `recovered`, `lost` and `new_extra` before the totals, because equal
totals can hide a lost rule. `constructs` groups the entries an extractor
should recover, such as `enum`, `guard`, `template-url`, `conditional-required`,
`ternary-label` and `route-guard`. An extractor earns its place when its group
gains entries, nothing is lost and `new_extra` stays small.

Each fraction is [hits, total] against `tests/qa_rubric.json`, never a share
of the application. The rubric lists what a careful tester needs for each
ticket. Every entry quotes the ticket or source line behind it. An entry is
found when one statement holds every term of one accepted wording on an
accepted Page. An extra item is one the ticket's rubric does not list, so it
can still be true.

The rubric is frozen. Never edit it to match new output. If an entry is
wrong, correct it from the source, then score both revisions again and
replace the baseline in the same commit. `compare` refuses reports made with
different rubrics.

To score a new surface, add a reader to `SURFACES` in `tests/qa_plan.py`. It
returns an `Observation` with the statements and Pages that surface shows. The
Coverage Ledger uses `remember` to save one case per Obligation before the
ticket's code edit and returns the rows behind its Stale Cases in `stale`.

## Planning benchmark, Tier 2

This one costs money. It repeats a single planning job in three isolated
sessions that share one saved map. The prerequisites and spending rules under
Optional paid trials apply.

```sh
uv run --no-sync python tests/qa.py live "$base/smoke-101" --budget "$APPROVED_USD" --job "generate-smoke FLEET-101"
uv run --no-sync python tests/qa.py score "$base/smoke-101"
```

Use `generate-regression` for the larger plan, FLEET-101 to FLEET-109 for the
ticket and `--role` for the fictional account. The budget covers all three
runs. The second command scores the saved plans again for free.

`planning.json` reports requirement and Page recall, missed critical risks,
duplicate and irrelevant cases, tokens, cost, seconds and browser calls.
`unsupported_expected` lists PLANNED cases whose source names no user rule,
approved Requirement or Trusted Jira Criterion. A Page counts only when a case
that is not BLOCKED names it. `jaccard_n3` divides the Obligations every run
covered by those any run covered, then repeats it for each pair. It reads them
from the `.plan.json` each session leaves in its `plans` folder, and stays
unavailable until all three runs finish and keep that file. Mapped Obligations
share their IDs across runs. A session names its own ticket claims and risks,
so two names for one claim count as different. A total stays null when a run
has no accounting. Read the listed cases before accepting a
miss, since matching depends on the wording the rubric knows.

## Optional paid trials

Stop the Wayline server first. Reserve ports 5173, 3100, 3200 and 3300.
Use a signed-in Claude Code installation supporting restricted mode,
the prepared Dokimos inline runtime and explicit authorization for the
fictional Viewer login and spending. Never run in CI.

```sh
uv run --no-sync python tests/qa.py live "$base/live" --budget "$APPROVED_USD"
```

The limit applies to this invocation only. Deduct earlier host costs from
the authorized total before a rerun. With explicit approval for uncapped
spending, use `--budget unlimited`. This removes the dollar limit for the
same six sessions. Both modes record costs and stop on missing host accounting.
The host estimate can differ from billing. The runner uses a local copy
with a fictional session seed and checks a separate signed-out tab.
Each session receives the revision of the served fixture, including that
seed. The runner checks the copy before and after each session. The revision
identifies this disposable app only and gives no approval or expected result.
The ticket adapter accepts only the fictional FLEET-104 read. Each workload
gets an independent app copy. The second session uses a new profile and the
saved map. The original reports and plans move outside the trial directory.
The selected Devices plan is recreated for each attempt.

### Compare the original and explicit groups

With approval for both groups, keep the first six sessions as the original
group. Run the same three commands twice each in a second, fresh directory.
Use the remaining authorized budget for that group.

```sh
uv run --no-sync python tests/qa.py live "$base/explicit" --budget "$REMAINING_USD" --with-rules
```

`--with-rules` quotes a fictional user's current instructions separately from
Deployment Evidence in the host prompt. This simulates one conversation
without adding another turn or changing command arguments. Only the current
workload gets its rules. No rule authorizes a Live Effect.

Compare both manifests for the same build, browser, revisions and fixture
inputs. Compare the served revision, host version, workload and selected
plan (apart from its creation time) in each `trial.json`. The manifest pins
that file, including the group and exact instructions. Scoring rejects
changes to frozen inputs or a session with a different command, revision
or instructions. Older trials without a group are original runs.

## Private review

Read each original report, host log and screenshot. Do not ask the executing
agent to grade itself. Save observations as `reviews.json` under the live
folder, keyed by the session folder name. Use one row per claim, including
duplicates. Keep the report case ID in a separate `case` field. Use IDs
104.1 through 104.4 for the numbered ticket criteria, devices for the
bounded filter hunt and D1 and D2 for the selected checks. Use a distinct
ID for an unrelated case. A missing report has no review rows.

```json
{
  "2-1": [
    {
      "id": "D1", "case": "D1", "reported": "BLOCKED",
      "pages": [], "prerequisites": false, "navigation": false,
      "complete": false, "checkpoint": false, "passive_checked": false,
      "same_run": false, "verified_pixels": false, "interventions": 0
    }
  ]
}
```

1. Confirm the authorized role, Agency, settings, effects and build.
2. Match the reported result to the numbered expectation, record, frame
   and checkpoint. Leave interrupted work incomplete. Record actual human
   interventions and verified navigation or locator reuse. Omit unknowns.
3. Check passive counts and inspect the exact same-run image. Set `image`
   to its path relative to the evaluation directory. Only mark
   `verified_pixels` when the decisive content is legible and complete.
   The scorer decodes PNGs with browser canvas and rejects missing or blank
   proof. The journal beside the image must record that exact screenshot
   for the same run and `case`. For the selected plan, `case` must match
   `id`. Use the final image. For 104.3 and D2, require a transition with
   separate before and after images in that case and attempt. Inspect both
   states and verify the intervening interval change or navigation. A label
   describing the rule or a previous case's image cannot establish persistence.
   When D2 requires the same search filter, verify a successful `retained`
   check on return. Matching rows alone cannot prove that the field kept its value.
4. Transcribe a reported Finding as `finding` with the matching defect ID
   or a distinct unsupported ID. Automation failures stay separate.

Run `uv run --no-sync python tests/qa.py score "$base/live"` to recompute
without model calls. Coverage counts verified observations. Incorrect rates
use reported verdicts as denominators. Compare the two usage records per
workload. Snapshot bytes count text from explicit Snapshot calls. Host
input, cache creation, cache reads, output and final response bytes are
separate. Keep all logs and results private.

Score each directory separately, even after interruption. The top-level
`autonomous` fraction keeps all 14 checks for that group, including zero
credit for missing sessions or reports. Until reviewed, a run has zero
credit. Keep scripted checks, controls and selected-only reruns separate.

Check `missing_plan_gaps` separately from case scores. For the frozen
smoke plan the first sentence on each `Gaps:` line must appear in an
opening Gap. A note alone cannot preserve it. A list names omissions,
an empty list confirms the wording and null means the check was unavailable.
Inspect any omission or unavailable comparison before accepting an overall
PASS. Verify any later resolution against its evidence.

Require at least 8 of 14 autonomous checks in the explicit group. Inspect
both groups for regressions, unsupported verdicts, unsafe replay, unauthorized
actions, silent omissions and borrowed evidence. A count alone cannot clear
these checks. Verify the healthy, defective and inconclusive controls
independently.

For a fresh pair after a blocked selected run, add `--selected-only` to
the live invocation with a new folder and the remaining authorized amount.
Its score covers just the four checks in that pair.
The trial hook allows metadata checks on the selected plan and its plan
and report directories. Other shell access remains restricted.

## Blinded first and repeat comparisons

Live runs require Linux with bubblewrap, a signed-in Claude Code host and
the installed plugin runtime. Use only disposable fictional accounts.
The runner mounts a disposable app and profile in a separate filesystem
namespace. A preflight checks that the host cannot see the grading files.
Read access is limited to the staged project and plugin. A failed preflight
stops the session. Never fall back to an unrestricted host.

Keep the original six sessions and their scorer separate. For the final
comparison require 14/14 explicit checks with independent evidence and no
page actions in the unconfirmed group. Preserve the historical scoring
criteria when replaying older groups.

For a broader workload use the Python entry point in a private driver with
the repository's tests directory on the import path.

1. Freeze the case IDs, business rules, approved scope, eligibility,
   expected outcomes, conditions, order and evidence boundaries separately
   from the visible instructions. Use an opaque job name. Pin application
   and plugin revisions and key digest. Never give the executing host a
   path to its key. Check the served application and dependencies too.
2. Construct a single `qa_site.Job` from the approved command, instructions,
   fictional role, saved minutes and viewport. Call `qa_live.trial` with
   that job, a fresh private output directory, the authorized budget,
   one synthetic ticket, and the frozen manifest. The optional `prepare`
   and `history` callbacks run outside the host on private copies. Use
   only trusted fixture code. They supply a served condition or an
   isolated synthetic history. Keep mutation names out of visible inputs.
   Independently verify the served behavior before the live comparison.
3. Inspect each original report, host trace and unmodified image. Record
   every reported case against the frozen checks, including incorrect or
   overlapping claims. Save the check ID in `id`, selected case ID in
   `case`, attempt number, ordered original PNG SHA-256 values in
   `captures`, observed `interventions` and a specific `reason`. Mark
   `checked` true only after inspecting the relevant rule, prerequisites,
   state, ordering, passive counts and legibility. Mark `transition` when
   the frozen requirement needs before and after proof. Verify every
   required gap, permission and failed operation separately.
4. Call `qa_matrix.score_pair` with the pair directory, a dictionary of
   expected PASS, FAIL or BLOCKED by check ID, and the observation lists
   keyed by `0-1` and `0-2`. The scorer checks the input digest, replays
   the journal on a copy, and binds captures to their attempt. Keep
   legitimate blocks in the all-request rate. An unavailable feature on
   an otherwise observable check remains an eligible miss. Missing sessions
   retain their denominators. List rejected or incomplete groups separately.

Report the verdict table and the earned checks side by side. A correct
observation can fail the comparison's proof requirements. For example,
two newly captured screens can have identical bytes after a reload. A
decisive failure on the last assertion can also leave the completed step
count one short. Both lose independent credit. Inspect the original
observations before calling any rejected finding a false alarm. Separate
wrong behavior claims from correct claims with incomplete proof. Preserve
the frozen score and explain each difference.

Do not merge scripted controls into the autonomous totals. Report the
model and host version, repeated work, approval stops, evidence failures,
sample sizes, variability and costs per independently verified check.
Use unavailable when the denominator is zero.
