# 11. Keep production code under a hard line budget

Status: Accepted

Most of Dokimos is written by agents, which add code much more readily than they
remove it. A hard limit on production Python under `lib/` and `hooks/` makes
deleting code the default way to make room. The limit counts non-blank code
lines only, so docstrings and comments are free. `scripts/check` and CI enforce
it through `LINE_LIMIT` in `tests/check_release.py`.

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

## Consequences

Raising the limit is a deliberate release decision. Before proposing it, remove
dead or write-only code and say what was removed.
