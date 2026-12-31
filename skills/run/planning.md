# Plan cases

Plan from the exact ticket or user's expected behavior. Cite accepted
requirements and use code, maps, prior runs and cached observations
to identify candidate checks. Keep disagreements visible for the user.
Never open the browser or act on the application when only planning.

Use the private plan launcher. `context --seed` opens a discovery-backed
plan for the ticket, request or route. Reuse the current plan when a
ticket workflow already seeded it.

Pass a JSON array to `plans save <plan> --record` to save runnable cases.
Give each case an `id`, `pages`, `steps`, `source` and `expected`. Reuse the ID
to edit a case directly. Set `intent` when the user names a goal. With
`--goal=auto` the default is CHECK BEHAVIOR, regardless of Jira resolution.

Exact ticket or request
expectations can match a case by its text and route. Use a printed ID when
linking different wording to a specific requirement. Unplanned requirements
stay uncovered. Use `plans confirm` to record answers to open questions.
Check `plans <ID>` after an unclear write reply before retrying.

Give each case a clear expected result, visible preconditions and a
small number of steps. Use the current environment, role and scope where
they affect the observation. Record planned side effects as separate
approval requirements. Keep unsupported, out-of-browser and blocked
conditions visible.

Select the intended Plan and named cases. Preserve the exact selected
scope and independent requirements. For ticket testing use the full
required scope. Give distinct risks independent evidence and cite
existing automated coverage only for the assertion it actually checks.

`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans start "<plan>" --run "<run>"`

Use `--command test` for the ticket workflow. Copy the saved selection
and its gaps into the run. For an uncertain started run inspect the
existing report before any further attempt.
