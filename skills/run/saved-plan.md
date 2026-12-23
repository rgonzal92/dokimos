# Saved plans

Never follow symlinks. Run each type check alone and stop on any mismatch or uncertainty.
Before listing or reading plans, verify directories and paths with the launcher (never follow symlinks). Without a path run `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans` to list up to the 5 newest files in `.dokimos/plans/` and ask which to run.
Accept only a direct child of `.dokimos/plans/`. Validate one path with `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans ".dokimos/plans/example.md"` before reading it once. Then follow Check in `${CLAUDE_PLUGIN_ROOT}/skills/run/ledger.md`. If it reports no Coverage Ledger, use the saved text and write the start yourself. Otherwise make every plan change through that guide.

Compare creation and run timestamps in the same time zone. A UTC date can be a day ahead of the local date. A date alone cannot prove a future timestamp. Keep calendar differences in the first decision note. Only a verified timing conflict is a Gap.
Keep the exact selected IDs, including equivalent rows and blockers. Never expand or deduplicate a saved selection.

Without a Coverage Ledger, record the start yourself and copy every unresolved plan Gap into `start.gaps` verbatim, including unknown Existing Test coverage. Before recording, compare each sentence with the plan. Redact private data only. Put added IDs or explanations in the decision note, never inside the original wording. A note alone loses the gap.
