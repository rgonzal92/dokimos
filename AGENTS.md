# AGENTS.md

## Agent skills

### Issue tracker

Issues live in this repo's GitHub Issues, managed with the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Before merging

Fetch `origin/main` and verify its commit and the tested PR head. Run
`uv run --no-sync python tests/check_release.py <base-sha> <head-sha>` with those commits.
Stop on failure. Rebase and retest if the base advances. Repeat the check if either commit changes.
Every change to the shipped build or tool definitions needs a higher version.
