---
name: bug-hunt
description: Investigate a scoped risk in a staging application and save a local evidence report.
argument-hint: "<route or risk>"
disable-model-invocation: true
---

# /dokimos:bug-hunt

Investigate the requested risk and distinguish observed symptoms from
confirmed defects. Follow `${CLAUDE_PLUGIN_ROOT}/skills/run/SKILL.md` for
authorization and evidence. Start the selected plan with `plans start PLAN --command bug-hunt --run RUN`. Hold unclear expectations
and unapproved effects. Report reproducibility, conditions, evidence,
remaining uncertainty and the local report path.
