# 16. Derive reports and verdicts from recorded Case Evidence

Status: Accepted. This consolidates earlier amendments on admission,
assessment, recovery and grading.

## Decision

Use the append-only journal in the private ledger database as the source
of truth. Record the requested scope, execution selection, application
revision, expectations and unresolved prerequisites at run start. A
plan provides intent. Only a recorded run can provide live evidence.

### Admit actions before dispatch

Bind a decision and its batch to the run, case, Attempt and current
Snapshot. Check authorization, origin, account and configured context
markers before protected work. Claim the batch before dispatch and
retain its identity across interruption. A claim with an uncertain
outcome cannot be sent again. A clearly unsent operation can be
distinguished from one that might have reached the application.

Recheck the visible target, frame and state when acting. Stop on a
changed session, lost typing focus or uncertain click. Re-establish the
context before a safe follow-up. Never repeat a change just to obtain
better evidence. Track outstanding cleanup with the owned record and
version, as described in ADR 0005.

### Assess observations

The agent compares expected and actual behavior, describes relevant
errors and judges what the observations show. Code checks the evidence
bindings and computes totals. Every PASS or FAIL needs a recorded
observation with passive counts and a valid private PNG whose SHA-256
matches the journal. Recheck the saved file when grading historical
observations too. Missing, damaged or inconsistent evidence blocks a
verdict. A later pass cannot erase an unresolved contradiction.

For transitions capture both states of the same record. For persistence
reopen the item and check the saved value independently. A successful
request alone cannot establish the saved value. Use ADR 0020 for passive
API checks, ADR 0021 for accessibility and stability, and ADR 0022 for
the limits on independent reads. For intermittent symptoms keep the
declared sampling context and evidence for the relevant Attempts.

### Preserve history

Record reviews and corrections as new entries. Keep earlier failures,
interruptions and their evidence available for inspection. Verify the
deployment before claiming a fix, including the relevant components
when deployment evidence is available. Findings have their own status
history under ADR 0003.

## Consequences

Rendering a report cannot perform an action or change a Finding.
Report pass, failure, blocked, Attempt and error totals from the journal.
Keep advisory observations visible and required gaps unresolved until
there is evidence. Save redacted drafts locally. Review private images
before sharing and keep raw console data outside agent access.
