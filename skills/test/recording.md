## Recording Findings

Before assessment, compare the observed behavior, rule, checkpoint, trigger,
verified conditions (including role), symptom and shared dependencies with
the original Case Evidence. Use the exact Page pattern recorded by the
browser. A title, fingerprint or shared component alone proves no match.
For a confirmed match set `finding` to the original ID and explain the
comparison in `match_basis`. Otherwise omit both. Keep possible matches
separate. Mention any missing or conflicting evidence in the Run Report.

Put the observed symptom
in `actual`. Use the decision's `checkpoint` and `conditions` fields and
keep the redacted reproduction steps in `note`. Save the Finding after
assessment with the final batch ID. For incidental observations,
assess the case expectation separately. Use `"relevance":"unrelated"`
only with an explicit `"exclusion":"..."` citing evidence. Use `unknown` when unclear. Unknown relevance blocks
PASS. When the same check exposes more defects, include `incidentals`
as separate redacted strings with each ID, match basis and Exclusion.
Leave uncertain symptoms separate and use unknown for unclear relevance.
Use `cause` only with separate `independent_evidence`.

After a confirmed FAIL, save each observation once with the step 6 command.
Use the assessment's final batch ID, exact `actual` for `--symptom`, and a
short redacted `--trigger` such as "Recalculate". Include `--dependency` with
the verified shared operation from the first failure onward to link Pages.
Use the same trigger and dependency for a confirmed match. Each can have
up to 180 characters. Keep each Page's own steps in the decision note.
If recording is interrupted, retry only the identical command after checking
the report. Preserve conflicts separately. Never drop `--batch`, rewrite
evidence or repeat browser actions to force a match.

A new Finding starts OPEN. Recording a fresh, confirmed recurrence after
VERIFIED FIXED reopens the same ID, even on just one affected Page.
For a requested VERIFY FIX, check each distinct behavior in scope under
the original rule, checkpoint, trigger, record and conditions. Keep the
same source, shared aliases and dependencies. Link Deployment Evidence
to the correction on each affected component. Preserve the intermittent
profile and require at least the original threshold of independent checks.
Record `finding` and `match_basis` on matching assessments including passes.
Only identical checkpoints and conditions on the same Page can share
evidence. Never assign PASS to an unexecuted case or expand the selection.

After assessing those checks and recording failures, run once per matched ID
with the original trigger and dependency and this run's name.
`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" finding verify <id> --run <name> --trigger <trigger> [--dependency <operation>]`
Report covered and remaining Pages alongside Finding Status. Show the
exercised cases and any missing proof from the Run Report. Only complete
verification on one deployment in this run can record VERIFIED FIXED.
Partial coverage keeps an active Finding open even when a focused case
passes. Preserve case and ticket verdicts separately. On interruption
check the saved history and retry only the same recording command.

Only attach a ticket to a new Finding with proven relevance. Discovery during
a ticket check proves neither relevance nor cause. A pre-existing in-scope
contradiction still fails. Cite independent evidence for causation.
In the Run Report, record each observation with its Finding ID if known and any
“Page unknown” warning, even when the ID repeats.
