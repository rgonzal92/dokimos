---
name: setup
description: Prepare Dokimos for this application, check local settings and guide browser sign-in.
disable-model-invocation: true
---

Use only the installed plugin for guides and commands. Append each command to this prefix.
If variables are missing, reopen the project and type /dokimos:setup.
```sh
"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}"
```
For a Shared Browser release, skip setup and follow `skills/setup/shared.md`.
PDF checks are user-only. Follow `skills/setup/pdf-check.md` and never run pdf-check yourself.

## 1. Check before installing

Run `--check` alone to verify Node.js 24, npm, Git and the private install receipt. Never install system tools or browsers.
On `APPROVAL_REQUIRED <hash>`, explain that npm installs locked packages without running their
install scripts. Packages stay in private plugin storage. Wait for explicit approval for
this install. Stop if declined or unanswered.
Only then run `--install <hash>` with that exact hash. Recheck and ask again if the lock changes.
On error stop and explain the fix. Never bypass certificate checks or install globally.
On `READY` from either command continue immediately in this conversation.

## 2. Prepare the application

Install and `init` import earlier workspace records into the private ledger. Preserve all old files.
If migration fails, stop and report the problem. Never delete or reset the earlier workspace.
Run `init`. Unless it reports `Git ignores .dokimos`, stop and explain privacy risks before
collecting private details. Summarize fresh or configured state, installed browsers, optional
tools (`acli`, `glab`) and project markers. Follow `skills/setup/workspace.md` for questions.
Skip unavailable or configured options unless requested. Apply confirmed changes in one Edit to
`.dokimos/config.toml`. The Guard's diff confirms exact `[standing_approval]` text
and any Jira site, project and criteria sources verified per `skills/setup/jira.md`. Skip duplicate
chat confirmation. Stop if the edit prompt is missing or declined.
Run `doctor --jira` for requested Jira, otherwise `doctor`. Resolve failures except offline sources
before running `map sync` once for all configured sources. Report Generation and indexed files by
source. Use available results, retain Gaps and offline sources and separate informational Notes.
On failure label saved results historical. Suggest /dokimos:map when folders return.

## 3. Verify sign-in and Agency

Report browser readiness separately. Follow `skills/setup/sign-in.md` from the Info-only Check
through visible verification, including permission checks before closing tabs.
Only after verifying sign-in and the active Agency, finish with this message. Run neither command.

Dokimos is ready. You can now use `/dokimos:test <ticket>` to test a ticket or
`/dokimos:bug-hunt <route>` to look for defects on a Page.
