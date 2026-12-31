# Record and evaluate a run

If `plans start --run` already opened the run, use that run and its selection.
Otherwise append one `start` record before opening the browser. Include
the command, expected results, affected
routes, cases, blockers and assumptions. Include blocked cases in the record.
Use the configured ticket key or leave it empty for a user request.

`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" report RUN --record '<JSON>'`

Append only through the launcher. Keep private values, raw messages and
personal data out of notes and screenshots. Limit each record to 64 KiB.
Use JSON escapes for apostrophes in single-quoted arguments.

## Attempts

Before each action send the bound decision and batch in `browser_act`'s
`plan` together with the steps. Subsequent actions append their own batches.
Use the latest snapshot ID and Ref. Preserve the run, case, attempt and
application revision. Open a new attempt after a recorded failure where
there is a safe next step. Keep the original evidence. Use the recorded
handle for an interrupted run and follow the safety guide.

Confirm visible account, scope, role and prerequisites independently of
the result. Keep an unknown application revision explicit. VERIFY FIX and
build-dependent cases need current deployment evidence for each involved
component. Use the same verified revision while comparing results. Recheck
on an environment or revision change.

## Evidence

Record an observation, an owner-only PNG with its digest, and passive
error counts before appending a PASS or FAIL assessment. Capture images of
the initial and final state for transitions. Open redacted images when
appearance is the subject. Verify persistence by reopening the same
record and checking the saved value independently. A label or successful
HTTP response alone cannot prove persistence.

Use declared HTTP and accessibility checks only for the relevant endpoint
or area. Verify HTTP method and actual status with the passive monitor.
Treat errors, truncated scans, missing frames, backgrounds and stability
measurements in the context of the tested behavior. Keep uncertainty
blocked when the observations cannot prove a verdict.

A trusted Jira expectation uses the exact current wording and verified
citation provided by the launcher. Confirm other disputed requirements
with the user. Cite the source. Treat cached observations as context.

## Finish

Read `report RUN` and resolve only gaps for which you have new evidence.
Preserve the first failure or interruption. Keep required gaps blocking
and carry unrelated diagnostic observations in notes. Use code-computed
totals and include outstanding cleanup in the summary.

`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" report RUN --finish`

Save a confirmed Finding through the launcher with its recorded batch.
Report the local report and draft Jira comment paths. Never post to Jira.
