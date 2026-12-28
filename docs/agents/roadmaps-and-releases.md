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
  `Approve line cap 34,000` with the proposed number. Apply the approved
  change in that turn. Approval covers one change in this worktree.

Update `LINE_LIMIT` in `scripts/check-release.ts`, its boundary tests in
`tests/release.test.ts` and the documented count together. See
[ADR 0011](../adr/0011-hard-production-line-budget.md).

## When preparing a release

1. Check `SHIPPED` in `scripts/check-release.ts`. For a shipped change run
   `node scripts/bump-version.ts patch`. Add `--dry-run` for a preview or
   replace `patch` with an agreed higher version.
2. Review every listed file, including both root versions in the lock.
   Keep existing dependency versions unless the task needs a change.
3. Run the checks in `AGENTS.md`. The 34,000-line limit counts nonblank
   TypeScript code lines under `src/`, including multiline strings. Review
   the change from the exact base to the tested head with
   `node scripts/check-release.ts <base-sha> <head-sha>`.
4. Record hard-to-reverse decisions in `docs/adr/`. Keep roadmaps local.

## CI checks

Pull requests run release and quality checks alongside the `mcp`,
`remaining` and `extra` Vitest groups. A ready-for-review event repeats
the version check. Pushes to `main` also run the `browser` group.

Before merging, run `npm run check` and `npm test` locally on the final
revision with `DOKIMOS_TEST_GROUP` unset so all four groups run.

`vitest.config.ts` assigns each test file to one group. To run one group,
use `DOKIMOS_TEST_GROUP=browser npm test`, substituting `mcp`, `remaining`
or `extra` as needed. Review the first failed attempt and the numeric
timings in the job summary or its test metrics artifact before retrying.
