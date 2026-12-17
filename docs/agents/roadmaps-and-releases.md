# Roadmaps and releases

## When asked for a roadmap

Save the proposal under `.roadmap/` and stop. Separate verified findings from assumptions.
Use synthetic examples. Keep the plan, reviewer reports and private application details out of Git.
Put questions for the work agent in the reply for manual, redacted relay.

## When asked to run reviewers

1. Use the requested reviewers. If a private coordinator is available, follow its local instructions
   in `.roadmap/tools/README.md`. Give every reviewer the same frozen plan, checksum and commit.
2. Request independent reviews concurrently. Wait for all reports before editing. Resume interrupted
   waits without sending more prompts to active reviewers. Reject stale or incomplete reports.
3. Preserve every round. Check each finding against evidence, combine duplicates and explain conflicts.
   Revise the plan where justified. Repeat the review on each revision.
4. Only unanimous `Ready for Approval` with no open changes completes review. Summarize the changes
   and each reviewer's decision. Present the plan for user approval and stop.

Begin implementation only when the user asks to implement.

## When preparing a release

1. Check the changed paths against `SHIPPED` in `tests/check_release.py`. If the build needs a
   patch increase, run `uv run --no-sync python tests/bump_version.py patch` from the repository root.
   Use `--dry-run` for a preview or replace `patch` with an agreed higher version.
2. Review the four version changes and run `uv lock --check`. Keep dependency versions unchanged
   unless the task requires a dependency change.
3. Run the checks in `AGENTS.md`. The release check reports production Python lines and the change
   from the base commit. The 10,000-line limit covers Python files under `lib/` and `hooks/`.
   It excludes blank lines, comment-only lines and Python module, class and function docstrings.
   Lines shared with code still count, as do strings used for SQL, scripts and help text.

## When test times change

Use `PYTEST_ADDOPTS="--durations=0 --durations-min=0"` on the affected browser groups.
Update `COST` in `tests/conftest.py` from setup, call and teardown time per case.
Keep the workflow benchmark isolated. For a CI failure, inspect the first attempt's log
and available `test-metrics` artifact before retrying. Record the cause as unknown until verified.
