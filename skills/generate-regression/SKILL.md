---
name: generate-regression
description: Plan full regression cases for a ticket, branch diff, route or feature from saved evidence and save them as a private Test Plan.
argument-hint: "<ticket | --diff <base> | route, symbol or feature phrase>"
disable-model-invocation: true
---

# /dokimos:generate-regression

Cover each affected route, changed action and relevant boundary. Check shared consumers and cross-screen dependencies when the cited source supports them.

Use the generator workflow in `${CLAUDE_PLUGIN_ROOT}/skills/run/plan-format.md`.
