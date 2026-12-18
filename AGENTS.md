# AGENTS.md

## Agent skills

### Issue tracker

Issues live in this repo's GitHub Issues, managed with the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

For roadmap creation or review, implementation approval and releases, read `docs/agents/roadmaps-and-releases.md`.

## Testing

Use this policy for new roadmaps. It supersedes older instructions to run the full suite serially.

- During development, run the affected tests and `scripts/check` for the lock, production line
  budget, lint, formatting and types. The working count includes new, non-ignored Python files.
- Before merging, run the full suite once on the final revision with
  `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 uv run --no-sync python tests/run_parallel.py`.
- Run the full suite serially only to investigate a failure or verify changes to how
  the runner selects or runs tests. A serial pass cannot clear a parallel failure.

## Recurring corrections

When a correction could recur, add a check first: a test in `tests/test_core_and_budgets.py`,
a ruff rule or a hook in `.claude/settings.json`. Add prose to `CODING_STANDARDS.md` only for judgement calls.
Lower a `*_LIMIT` when the count falls. Raising one asks the user first.
Split code the size check flags. Delete dead code vulture finds; `tests/vulture_whitelist.py` holds only
false positives, and adding one asks the user first.
Add a test only for behavior that could break, never to raise coverage (CODING_STANDARDS rule 17).
Treat code comments as hints: when one conflicts with a test or an ADR, trust the check and fix the comment.

## Mutation checks

- During development use `scripts/mutate-changed --list`. After integrating all tickets, review fixes and
  version changes, run `scripts/mutate-changed` to completion. Repeat when inputs change. Both commands
  default to `origin/main`. Pass the fetched PR base as the last argument for another target.
- Keep waiting through the 30-second progress updates, including when another worktree has the lock.
  An interrupted or unverified run needs a retry. A timeout never counts as a pass.
- Add a regression test for each survivor that matters. Explain the remaining survivors in the PR.
- Push the tested commit. From its clean worktree run `scripts/mutate-changed --check` before opening a
  non-draft PR, marking it ready or merging. This verifies the saved report without running mutations.
  No report is needed if there are no eligible functions. Local Codex and Claude hooks check these
  GitHub CLI actions against the PR base and head. Website actions are outside the hooks.

## Practice app

If a sibling checkout `../dokimos-test-app` exists, use it to check Dokimos end to end. It is Wayline, a fictional
fleet app with nine practice tickets. Its `scenarios/evaluation.md` explains the checks and expected results.

Before merging a change to mapping, tracing, browser control or the skills, run `uv sync --locked` and
`export DOKIMOS_CHECKOUT="$(git rev-parse --show-toplevel)"` in the Dokimos worktree under test.
Then enter Wayline in the same shell and run:

1. `npm run dev` in the background. Keep ports 5173, 3100, 3200 and 3300 free.
2. `python3 scenarios/check_source.py`, then `python3 scenarios/check_browser.py`.

Confirm the scripts print the revision under test. Unset `DOKIMOS_CHECKOUT` when finished.
`check_source.py` fails when its gaps differ from
`scenarios/source_baseline.json`. Use `--update-baseline` there only when your change explains every difference,
and report each one. Skip these checks for unrelated changes.

## Before merging

Fetch `origin/main` and verify its commit and the tested PR head. Run
`uv run --no-sync python tests/check_release.py <base-sha> <head-sha>` with those commits.
Stop on failure. Rebase and retest if the base advances. Repeat the check if either commit changes.
Every change to the shipped build or tool definitions needs a higher version.
