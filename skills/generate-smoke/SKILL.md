---
name: generate-smoke
description: Plan the core smoke cases for a ticket, branch diff, route or feature from saved evidence and save them as a private Test Plan.
argument-hint: "<ticket | --diff <base> | route, symbol or feature phrase>"
disable-model-invocation: true
---

# /dokimos:generate-smoke

Cover P0 and P1 readiness, the main action and its key result. Add a negative or boundary case when a core criterion or critical risk requires it.

Use the generator workflow in `${CLAUDE_PLUGIN_ROOT}/skills/run/plan-format.md`.
