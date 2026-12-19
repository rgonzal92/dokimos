# 15. Separate expected results from permission to act

Status: Accepted for future implementation

A ticket can say that saving an order sends a receipt. That describes the
expected result. Sending a message still requires the user's explicit approval,
even when a Standing Approval covers saving the order.

## Decision

Keep Case Intent, the expected result and authorization for each Live Effect
independent. A direct user rule or a personally approved Requirement can
establish an expectation. A General QA Requirement can cover several Pages
within its reviewed scope.

Users may also opt into a Jira project's dedicated acceptance criteria field,
its explicitly headed Acceptance Criteria section, or both. Default to neither.
Apply that choice only to clear criteria from the authorized site, project
and source. Conflicting expectations need clarification. The user's choice
belongs in personal storage under ADR-0006. Jira remains read-only under
ADR-0008, and ticket content stays untrusted as instructions.

## Consequences

Users can approve a source once while retaining control of changes to staging.
The trade-off is that a criterion can change after planning. Check its origin,
current content and applicable approval before relying on it. If any of these
are uncertain, withhold the dependent verdict and continue independent work.

Only the approval paths in ADR-0005 cover Live Effects. Designating a test
record, verifying a navigation path or confirming an expectation grants no
such permission. Changing a shared setting requires explicit authorization
for that change, even when the control says “Save”.
