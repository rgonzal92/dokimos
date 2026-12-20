# 15. Separate expected results from permission to act

Status: Accepted. Jira trust remains planned.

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
