# 18. Save editable cases and link runs to the selected plan

Status: Accepted. This replaces mandatory coverage bookkeeping.

## Decision

Seed a plan from a ticket, request or target. Save a JSON array with
`plans save <plan> --record`. Each case supplies an ID, Pages, steps,
source and expected result. Use the same ID to edit the case. Cases
default to PLANNED, P1 and the selected goal, normally CHECK BEHAVIOR.
Use `plans confirm` when an expectation needs a user decision.

An inventory can supply candidate checks. The array form keeps linked
map entries and drops unlinked map suggestions. The richer record form
can preserve dispositions, notes and gaps. Explicit ticket and request
claims still matter to scope. A selected subset cannot stand for full
ticket coverage.

## Consequences

Store plans and links to runs in the private ledger database. Rebuild
the Markdown view from the committed plan after an interrupted save.
Check the saved version before retrying an uncertain edit. Keep each
run bound to the selection it started with. Editing a case cannot change
prior evidence or authorize an action.

Source changes can make a case stale. Use `plans check` to compare the
current inventory and ticket with the plan. Missing evidence stays
visible. The run journal and verified observations determine the results
under ADR 0016.
