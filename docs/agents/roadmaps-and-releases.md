# Roadmaps and releases

## When asked for a roadmap

Save the proposal under `.roadmap/` and stop. Separate verified findings from
assumptions. Use synthetic examples. Keep the plan and private application
details out of Git. Put questions for the work agent in the reply for manual,
redacted relay.

Begin implementation only when the user asks to implement.

## When preparing a release

1. Check `SHIPPED` in `scripts/check-release.ts`. For a shipped change run
   `node scripts/bump-version.ts patch`. Add `--dry-run` for a preview or
   replace `patch` with an agreed higher version.
2. Review every listed file, including both root versions in the lock.
   Keep existing dependency versions unless the task needs a change.
3. Run the checks in `AGENTS.md`. Review the change from the exact base to the
   tested head with `node scripts/check-release.ts <base-sha> <head-sha>`.
4. Record hard-to-reverse decisions in `docs/adr/`. Keep roadmaps local.

## CI checks

Pull requests and pushes to `main` run release and quality checks alongside
the `essential` Vitest group (Guard, MCP, runtime, workflow, release, budgets
and source-quality tests). A ready-for-review event repeats the version check.

Before merging, run `npm run check` and `npm test` locally on the final
revision with `DOKIMOS_TEST_GROUP` unset so all groups (including `browser`)
run.

`vitest.config.ts` assigns each test file to a group. To run one group, use
`DOKIMOS_TEST_GROUP=essential npm test`, substituting `browser`, `mcp`,
`remaining` or `extra` as needed.
