# 11. Keep production code under a hard line budget

Status: Accepted

Most of Dokimos is written by agents, which add code much more readily than they remove it. A hard limit on
production Python under `lib/` and `hooks/` makes deleting code the default way to make room. The limit counts
non-blank code lines only, so docstrings and comments are free. `scripts/check` and CI enforce it through
`LINE_LIMIT` in `tests/check_release.py`.

The limit started at 10,000 lines and was raised once, to 15,000, when a planned roadmap could not fit after
cleanup.

## Consequences

Raising the limit is a deliberate release decision. Before proposing it, remove dead or write-only code and
say what was removed.
