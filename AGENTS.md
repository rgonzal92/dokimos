# AGENTS.md

## Agent skills

### Issue tracker

Issues live in this repo's GitHub Issues, managed with the `gh` CLI. See
`docs/agents/issue-tracker.md`.

### Triage labels

Default labels: `needs-triage`, `needs-info`, `ready-for-agent`,
`ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See
`docs/agents/domain.md`.

For roadmap creation or review, implementation approval and releases, read
`docs/agents/roadmaps-and-releases.md`.

## Testing

Use Node.js 24 LTS. Install locked dependencies with `npm ci --ignore-scripts`
and run `scripts/check-env`. Run the affected Vitest tests while developing.
Regenerate the bundled Guard with `npm run build:guard` after hook changes.
Regenerate isolated Map Lookup workers with `npm run build:readers` after
changes to their inputs. Include any updated tracked assets in the commit.

Run `npm run check` and the full parallel suite with `npm test` on the final
revision before merging. Check every failed test and job. A focused pass
cannot clear a parallel failure. CI runs browser tests under Xvfb. Use an
available local display for the same checks.

## Recurring corrections

For repeatable checks prefer a regression test, a Biome rule or a hook.
Use `CODING_STANDARDS.md` for judgement calls. Lower a `*_LIMIT` when its
count falls and ask before raising one. For `LINE_LIMIT` follow
`docs/agents/roadmaps-and-releases.md` in both directions. Split code
the size check flags and delete unused exports. Follow rule 17 for tests.
When comments conflict with tests or ADRs, trust the check and fix the comment.

## Practice app

If a sibling checkout `../dokimos-test-app` exists, use it to check Dokimos end
to end. It is Wayline, a fictional fleet app with nine practice tickets. Its
`scenarios/evaluation.md` explains the checks and expected results.

Before merging a change to mapping, tracing, browser control or the skills, run
`npm ci --ignore-scripts` and
`export DOKIMOS_CHECKOUT="$(git rev-parse --show-toplevel)"` in the Dokimos
worktree under test. Then enter Wayline in the same shell and run:

1. `npm run dev` in the background. Keep ports 5173, 3100, 3200 and 3300 free.
2. `python3 scenarios/check_source.py`, then
   `python3 scenarios/check_browser.py`.

Confirm the scripts print the revision under test. Unset `DOKIMOS_CHECKOUT` when
finished. `check_source.py` fails when its gaps differ from
`scenarios/typescript_baseline.json`. Use `--update-baseline` there only when your
change explains every difference, and report each one. Skip these checks for
unrelated changes.

## Before merging

Push the tested commit. Open a non-draft PR, mark it ready or merge it from a
clean worktree on the PR branch. Local Codex and Claude hooks check the
repository, PR base and head for these GitHub CLI actions.

Fetch `origin/main` and verify its commit and the tested PR head. Run
`node scripts/check-release.ts <base-sha> <head-sha>` with
those commits. Stop on failure. Rebase and retest if the base advances. Repeat
the check if either commit changes. Every change to the shipped build or tool
definitions needs a higher version.
