# Saved plans

Keep the private Coverage Ledger and any older files intact. Use only the launcher to list and read saved plans. Never open the databases, follow symlinks or write a plan by hand.

Without a plan ID run `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans` to list up to five recent IDs and ask which to run.
Render the selected plan with `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans "<plan>"`. Read the resulting `.dokimos/plans/<plan>.md` once. Stop on any mismatch or uncertainty. Follow Check in `${CLAUDE_PLUGIN_ROOT}/skills/run/ledger.md`. Make every plan change through that guide.

Compare creation and run timestamps in the same time zone. A UTC date can be a day ahead of the local date. A date alone cannot prove a future timestamp. Keep calendar differences in the first decision note. Only a verified timing conflict is a Gap.
Keep the exact selected IDs, including equivalent rows and blockers. Never expand or deduplicate a saved selection.

Use the Coverage Ledger to start the run. Preserve every unresolved plan Gap verbatim in the start, including unknown Existing Test coverage. Redact private data only. Put added IDs or explanations in the decision note. A note alone loses the gap.
