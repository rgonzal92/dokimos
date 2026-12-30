# Plan cases

Plan from the exact ticket or user's expected behavior. Cite accepted
requirements and use code, maps, prior runs and cached observations
to identify candidate checks. Keep disagreements visible for the user.
Never open the browser or act on the application when only planning.

Use the private plan launcher. `context --seed` opens a discovery-backed
plan for the ticket, request or route. Reuse the current plan when a
ticket workflow already seeded it. In `plans save`, exact ticket or request
expectations can match a case by its text and route. Use a printed ID when
linking different wording to a specific requirement. Unplanned requirements
stay uncovered. Record unresolved decisions with `plans confirm`. Check `plans <ID>` after an unclear
write reply instead of retrying it blindly.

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
