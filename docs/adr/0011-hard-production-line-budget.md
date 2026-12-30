# 11. Keep production code under a hard line budget

Status: Superseded (removed). Production line counts are still reported, without a hard cap.

Most of Dokimos is written by agents, which add code much more readily than they
remove it. A hard limit on production TypeScript under `src/` makes
deleting code the default way to make room. The limit counts non-blank code
lines only, so comments are free. `scripts/check` and CI enforce
it through `LINE_LIMIT` in `scripts/check-release.ts`.

The limit started at 10,000 lines and rose to 15,000 when a planned roadmap
could not fit after cleanup.

## Raise the production limit to 16,000 lines

At 15,000 lines, the audit found no unused code or write-only data paths
that were safe to remove. Sharing TypeScript analysis, route extraction
and Source Map update rules freed 56 lines. The next mapping and
Requirement changes were estimated to need 540–900 lines. A 16,000-line
limit leaves 156 lines for corrections at the high end of that estimate.
The separate limits on individual functions, modules and tool definitions
still apply.

## Approval for production cap changes

The user's explicit approval of the proposed value is the only prerequisite
for changing `LINE_LIMIT` in `scripts/check-release.ts`, in either direction.
The agent can make the edit after approval. A cleanup audit and a manual
edit by the user are optional. A lower line count leaves more room under
the same cap.

Claude Code asks about the proposed edit. Codex checks a user reply naming
the new cap because its edit hook cannot pause for approval. The hook stores
an empty marker in the worktree's Git directory for the session, turn and
exact old and new values. One matching patch consumes it. No prompt text
is saved by the hook.

This decision leaves the other budgets, frozen baselines and release checks
in place.

## Raise the production limit to 17,000 lines

At 15,919 production lines, the previous limit left 81 lines. Reconciling
ticket requirements, Git changes and affected Pages is estimated to add
600–1,000 lines. The user approved a 17,000-line limit, leaving 81–481
lines for corrections if the work stays within that estimate.

## Raise the production limit to 19,000 lines

At 16,560 production lines, the previous limit left 440 lines. Planning
tests by risk, running live checks and tracking fixes across pages are
estimated to add 1,320–2,100 lines. The user approved a 19,000-line limit,
leaving 340–1,120 lines for corrections if the work stays within that estimate.

## Raise the production limit to 20,000 lines

The user approved 20,000 lines for case grading, private diagnostics,
control discovery, source classifications and journal enforcement.

## Raise the production limit to 22,000 lines

At 19,999 production lines, the user approved a 22,000-line limit to finish
test discovery, C# source analysis and permission helper mapping. The
individual module, function and tool definition limits remain unchanged.

## Raise the production limit to 22,500 lines

At 21,856 production lines, the previous limit left 144 lines. Protecting
browser actions after an entry moved a record was estimated to add 305
lines. The user approved 22,500 lines for this work.

## Raise the production limit to 30,000 lines

At 22,342 production lines, the previous limit left 158 lines. The user
approved a 30,000-line limit for test-generation architecture work
(obligation inventory, persistent Coverage Ledger, Playwright assertion
indexing and targeted extraction). The individual module, function and
tool definition limits remain unchanged.

## Raise the production limit to 34,000 lines

At 29,809 production lines, the previous cap left 191 lines. The user
approved a 34,000-line limit for API verification and accessibility testing.
The estimated 2,250–3,700 additional lines leave 491–1,941 lines of headroom.
Individual module, function and tool definition limits stay unchanged.

## Remove the hard production line cap

The hard production line cap (`LINE_LIMIT` in `scripts/check-release.ts`,
enforcement in `scripts/check-source.ts`, and the cap-approval workflow in
`scripts/budget.ts` and `.codex/hooks.json`) was removed. Both
`scripts/check-source.ts` and `scripts/check-release.ts` continue to report
the production TypeScript line count and revision growth for visibility.
Per-function, per-module, comment, patch, Guard and duplication checks remain
in place.
