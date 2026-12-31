---
name: test
description: Verify a ticket or objective with a local evidence report.
argument-hint: '[ticket] [--request "<objective>"] [--page <route>] [--goal <intent>]'
disable-model-invocation: true
---

# /dokimos:test

Verify the ticket, user objective or both. Keep each instruction and its
authority separate. Routes are optional. Discover the application from
available evidence, including authorized exploration. Ask only about
material intent, access or permission that remains unresolved.

Use `${CLAUDE_PLUGIN_ROOT}/skills/run/planning.md` for the plan and
`${CLAUDE_PLUGIN_ROOT}/skills/run/SKILL.md` for authorization and execution.
Use `--command test`. Report the supported outcome, outstanding checkpoints
and local report location. Never post to Jira.
