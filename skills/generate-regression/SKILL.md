---
name: generate-regression
description: Plan full regression cases for a ticket, branch diff, route or feature from saved evidence and save them as a private Test Plan.
argument-hint: "<ticket | --diff <base> | route, symbol or feature phrase>"
disable-model-invocation: true
---

# /dokimos:generate-regression

Choose regression checks for the requested behavior and credible risks.
Explain relevant boundaries, shared dependencies and omitted requirements.
Use `${CLAUDE_PLUGIN_ROOT}/skills/run/planning.md` and return the saved plan,
coverage and blockers. Do not execute it.
