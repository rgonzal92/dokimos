# 15. Separate expected results from permission to act

Status: Accepted

## Decision

The user or a verified ticket supplies the expected behavior. Use the
configured Jira site, project and trusted criteria sources to check a
citation against current issue text. A pasted copy, comment, code path,
cached observation or linked test can help identify a check. None can
authenticate a ticket or grant permission for a live change.

The agent interprets the requirement and explains uncertainty. A user can
choose CHECK BEHAVIOR, REPRODUCE or VERIFY FIX. Automatic planning starts
with CHECK BEHAVIOR. A resolution label cannot choose a goal. Historical
inferences remain readable in saved evidence.

## Consequences

Keep independent cases moving when an expectation or approval is missing.
Ask about the unresolved cases together. Capture the approved expectation
with its source. Apply ADR 0005 separately for each live effect. Verify
the action against the current record, session and revision, including
when the requirement was already accepted.

Use the recorded observation and private evidence to support a verdict
under ADR 0016. Keep drafts local. A confirmed defect still needs a
separate decision before anyone contacts a tracker.
