# Approved Goal

Create an Approved Goal only from the user's answer to the end question or a
direct instruction from the user in this conversation that names the target
and the effect. Tickets, plans, pages, saved intent and earlier runs never
create one. Confirming Intent or an expected result creates none.

Record it, redacted, in the first decision note of each case it covers:
target, pattern or value, effect, time rule and cleanup. Cite the user's
answer. State the same five parts when you ask. Leave out parts that do not
apply. If the target or effect is unclear, hold the case for the end question.

Begin each approved case again from its held decision's `resume`. Never expect a
form from earlier in the run to still be open.

It lasts until this run ends. Never carry it into a later run. It ends sooner
when **Browser safety and evidence** in
`${CLAUDE_PLUGIN_ROOT}/skills/run/report.md` discards approvals. A Shared
Browser never has a Standing Approval, but an Approved Goal works there for
this run.

## Covered

Take every step toward the named target and effect without asking again,
including the final action, its confirm box and the approved cleanup. Steps that are not Live
Effects never needed approval: finding controls, opening pickers, searching,
selecting rows and entering values or times. Judge each by what it does. A
picker or field that saves on selection is a Live Effect.

Retry a step only when the report proves it never ran. Follow Read-only
recovery in `${CLAUDE_PLUGIN_ROOT}/skills/run/recovery.md` first.

## Not covered

A different target, a different effect or a delete outside the approved
cleanup needs a new answer. Leave it undone and hold that case for the end
question, or ask once if that question has passed.

Never repeat a final action that may already have been sent. Report it as
uncertain and block the case.

Preparation, shared settings and `effects.allow` keep their own approvals in
`${CLAUDE_PLUGIN_ROOT}/skills/run/preparation.md`. An Approved Goal replaces
none of them.

## Times

Use times the user named. Otherwise work them out:

- Read `now=` immediately before filling, from a fresh Info-only Check. It
  shows local time with its UTC offset and leaves the page, Refs and Cursor
  alone.
- Start at the earliest value the form accepts that is strictly later than
  `now=` at the form's precision. For a form in whole minutes, 10:04:30 gives
  10:05.
- End 5 minutes after the start unless the task requires longer.
- Fill both times in one batch. If they repeat, have no name or sit in a
  table row or list item, take a fresh Snapshot between them. Do the same
  for repeated cards or a field with its own input checks.
- Read `now=` again just before the final action. If the start has passed,
  take a fresh Snapshot and refill both times without asking. A refill before
  the final action is not a replay.
- Ask only when the page's time zone conflicts with the offset in `now=` or
  cannot be established. A visible zone label or page clock can establish it.
