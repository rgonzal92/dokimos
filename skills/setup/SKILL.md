---
name: setup
description: Prepare Dokimos for this application, check local settings and guide browser sign-in.
disable-model-invocation: true
---

Use only the installed plugin for guides and Dokimos commands. Append each command to this prefix.
If variables are missing, reopen the project and type /dokimos:setup.
```sh
"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}"
```
## 1. Prepare the Workspace

Run `setup preflight --json`. On `approval_required` explain the private, locked npm
installation with package scripts disabled. Then run this as its own command from the project folder:
```sh
"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" --request-install <lock>
```
Replace only `<lock>`, unquoted. Add no `setup`, `cd`, variable, pipe, redirect, `; echo` or second command.
The Guard must show the real `--install` command and fingerprint for approval. If it refuses the form,
correct it and retry once. If approval is missing, declined, unanswered or changed, report that nothing
was installed and stop. Never substitute a direct install, bypass certificate checks or install system
tools. On READY rerun preflight. If npm fails, report the supplied code and hint.
Keep registry settings intact and never request credentials or raw npm logs.

Require `status=ready` before collecting private details. This confirms Git exclusion.
Never initialize Git. A ready preflight alone proves no browser access.
On storage or import errors stop and preserve originals. For each sealed run in
`sealedRuns` tell the user to review `report ID` and finish manually with `report ID --finish`. Stop before browser work until the user resolves them. Rerun preflight to see any remaining runs.

## 2. Configure the workspace

Follow `${CLAUDE_PLUGIN_ROOT}/skills/setup/config.md`. Review changed settings
with the user, then rerun preflight. Refresh the map when sources are configured.
Report gaps and missing sources without assuming coverage.

## 3. Verify the browser

Follow `${CLAUDE_PLUGIN_ROOT}/skills/setup/browser.md` for sign-in, scope and
recovery. Compare the current Info-only Check with preflight before opening a
page. Report browser readiness and source coverage separately.
