# Roadmaps and releases

## When asked for a roadmap

Save the proposal under `.roadmap/` and stop. Separate verified findings from
assumptions. Use synthetic examples. Keep the plan and private application
details out of Git. Put questions for the work agent in the reply for manual,
redacted relay.

Begin implementation only when the user asks to implement.

## Changing the production line cap

Get the user's approval for the exact new cap before raising or lowering it.
No cleanup is required. Leave the cap alone when the code count falls.

- In Claude Code, use the edit approval prompt.
- In Codex, the user can trust the project's `UserPromptSubmit` and
  `PreToolUse` budget hooks through `/hooks`.
  State the current and proposed caps. Ask for a standalone message such as
  `Approve line cap 17,000` with the proposed number. Apply the approved
  change in that turn. Approval covers one change in this worktree.

Update `LINE_LIMIT` in `tests/check_release.py`, its boundary tests in
`tests/test_release.py` and the documented count together. See
[ADR 0011](../adr/0011-hard-production-line-budget.md).

## When preparing a release

1. Check the changed paths against `SHIPPED` in `tests/check_release.py`. If the
   build needs a patch increase, run
   `uv run --no-sync python tests/bump_version.py patch` from the repository
   root. Use `--dry-run` for a preview or replace `patch` with an agreed higher
   version.
2. Review and stage every file the script lists, then run `uv lock --check`.
   Keep dependency versions unchanged unless the task requires a dependency
   change.
3. Run the checks in `AGENTS.md`. The release check reports production Python
   lines and the change from the base commit. The 16,000-line limit covers
   Python files under `lib/` and `hooks/`. It excludes blank lines, comment-only
   lines and Python module, class and function docstrings. Lines shared with
   code still count, as do strings used for SQL, scripts and help text.
4. Before merging work from a roadmap in `.roadmap/`, record each
   hard-to-reverse decision it made in `docs/adr/`. `.roadmap/` stays local, so
   a reason left only there is lost.

## CI checks

Pull requests and pushes to main run the release checks and the test jobs in
parallel. A draft pull request skips only the version bump and runtime record
checks. Marking it ready reruns CI with both. Push work in progress as a draft,
and bump the version before marking it ready. `batches_for` in
`tests/run_parallel.py` decides which tests each job runs. Each job warms Chrome
before its timed MCP or CLI checks. Guard and CLI timings appear in the job
summary. Functional checks and subprocess timeouts still fail the job.

Weekly quality runs on main on Sundays at 08:00 UTC. To check coverage and the
Sonar quality gate sooner, run Weekly quality manually on main. The full hosted
suite uses `tests/run_parallel.py --hosted coverage`. The local pre-merge
command is unchanged.

## When test times change

Use `PYTEST_ADDOPTS="--durations=0 --durations-min=0"` on the affected browser
groups. Update `COST` in `tests/conftest.py` from setup, call and teardown time
per case. For a CI failure, inspect the first attempt's log and available
`test-metrics` artifact before retrying. Record the cause as unknown until
verified.
