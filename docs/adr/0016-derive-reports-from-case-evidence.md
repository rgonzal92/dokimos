# 16. Derive reports and verdicts from structured Case Evidence

Status: Accepted for future implementation

Ticket verification and exploratory testing both need to explain what ran,
what the browser showed and why each verdict follows. Independently editing
the narrative, counts and verdicts lets them disagree after an interruption
or a later successful check.

## Decision

Keep one private, append-only record of decisions and observations per run.
Identify the Test Case, attempt, expectation and source, verified conditions,
application revision and checkpoint. Link the observed result, screenshot
and passive error counts. Record any interpretation separately so a reader
can tell which conclusions required judgment.

Derive the Run Report, totals and verdicts from that record. Preserve the
original failure when later evidence arrives. If the user confirms an
expectation after a safe read-only check, grade that observation only when
it directly answers the confirmed expectation in the same run, Dokimos
build, application revision and verified conditions. Previous runs provide
leads only.

## Consequences

The Test Plan stays editable. Report generation must handle incomplete
records and missing evidence without inventing outcomes or replaying actions.
A confirmed in-scope failure takes precedence. An overall ticket PASS
requires at least one eligible check, passing evidence for every required
check and no unresolved Gaps. Otherwise the ticket is BLOCKED. An Exclusion
needs evidence and adds no coverage. A Hunt Result describes only the
exploration performed.

This adds a small record format to maintain. In return, the same evidence
produces the same decisions and totals, and rebuilding a report needs no
browser access. Existing reports remain readable without regrading them.
