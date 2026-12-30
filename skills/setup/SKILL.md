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
For a Shared Browser release, skip setup and follow `skills/setup/shared.md`.
PDF checks are user-only. Follow `skills/setup/pdf-check.md` and never run pdf-check yourself.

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

## 2. Confirm settings

Use the local facts and diagnostics per `skills/setup/workspace.md`. Skip questions for
unchanged valid settings. Apply confirmed changes in one Edit to `.dokimos/config.toml`.
Use `skills/setup/options.md` for optional diagnostics, screenshot masks and Start Checks.
Require the Guard diff to confirm any write policy and verified Jira criteria per
`skills/setup/jira.md`. Stop on missing or declined review. After edits rerun preflight,
discarding earlier profile evidence even for a browser path or URL change. Include
`--jira` for requested Jira validation. Require `settings=configured`, at least one
source and `browsers.configured=true`. Shared mode requires `browsers.sharedAvailable`.
Resolve missing display support for visible windows before launching.

Run `map sync --json` once alongside only the Info-only Check from `skills/setup/sign-in.md`.
Wait for both before any reset, login or page access. Report Generation and indexed files
by source, offline Gaps and separate Notes. On competing publication report the winning
Generation. For a historical result warn that coverage is out of date and suggest
/dokimos:map. Stop on blocked storage, missing results or unclassified errors.

## 3. Verify sign-in and Agency

Follow `skills/setup/sign-in.md` using the current Info-only Check and preflight results.
Report browser readiness separately from coverage. Keep any historical warning visible.
Only after verifying sign-in and the active Agency, finish with this message. Run neither command.

Dokimos is ready. You can now use `/dokimos:test <ticket>` to test a ticket or
`/dokimos:bug-hunt <route>` to look for defects on a Page.
