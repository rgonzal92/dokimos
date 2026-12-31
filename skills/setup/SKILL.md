---
name: setup
description: Prepare Dokimos for this application, check local settings and guide browser sign-in.
disable-model-invocation: true
---

# /dokimos:setup

Prepare this workspace using the application launcher.

```sh
"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" setup preflight --json
```

If installation approval is required, explain the locked dependencies
and use the returned lock digest with the install request.

```sh
"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" --request-install <lock>
```

Use `init` and the shipped config template for new workspaces. Preserve
existing data and review sealed runs before browser work. Report missing
dependencies, unreadable stores and migration issues. Never initialize Git.

Verify the exact base URL, authorized origins, marker identities and masks.
Use isolated only for disposable environments, read_only only for
server-enforced read-only access, and live for approved effects. Use scope
as the exact scope marker. Source repositories are optional. A full Jira
description grant needs explicit approval for this workspace, site and
project. Existing field and section grants keep their original limits.
Require personal review before trust and renew it when settings change.

Report readiness, build and remaining access needs. Follow
`${CLAUDE_PLUGIN_ROOT}/skills/login/SKILL.md` for user sign-in.

Local learning is optional. Explain that top-level `learn_observations = true`
permits short local observations after verified browser checks. Review the
exact settings with the user before workspace trust. This grants no application
actions. Configure the application revision, account, role and all relevant
tenant or organization markers for reliable reuse.
