---
name: generate-smoke
description: Plan the core smoke cases for a ticket, branch diff, route or feature from saved evidence and save them as a private Test Plan.
argument-hint: "<ticket | --diff <base> | route, symbol or feature phrase>"
disable-model-invocation: true
---

# /dokimos:generate-smoke

Select the checks most likely to expose a material readiness problem.
Include explicit requirements regardless of priority. Use
`${CLAUDE_PLUGIN_ROOT}/skills/run/planning.md` and return the saved plan,
coverage and blockers. Do not execute it.
