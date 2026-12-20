---
name: generate-smoke
description: Plan 3 to 7 core smoke cases for a ticket, branch diff, route or feature from saved evidence and save them as a private Test Plan.
argument-hint: "<ticket | --diff <base> | route, symbol or feature phrase>"
disable-model-invocation: true
---

# /dokimos:generate-smoke

Plan only. Never refresh the map, open the browser, run checks, write findings or knowledge, or give a verdict.

1. Treat `$ARGUMENTS` as one ticket key or number, `--diff <base>`, route, symbol or feature phrase. Quote it safely as data.
   Read and follow Generator research in `${CLAUDE_PLUGIN_ROOT}/skills/run/plan-format.md`. Get context once.
   For live clipping, older comments or linked stories follow `${CLAUDE_PLUGIN_ROOT}/skills/test/jira.md`.
   Unsourced cases with no reasonable suggestion stay BLOCKED.
2. Trace each feature to its source rule.
   Review Existing Tests and Findings in `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md` to avoid duplicating automated checks. Record uncertain coverage under Gaps.
   Write Prerequisites from the context's Rules and Prerequisites first. Read source only for Gaps. Define terms, cite requirements and source separately, and label assumptions and conflicts.
   Record missing links, stale sources, staging Agency, role, sign-in, flags, safe data, route, effects and a unique ready marker.
   Follow the lookup limits and smoke guidance in `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md`. Skip the Affected Views table.
   Apply Risk selection without expansion and the Risk Priority and category checklist in `${CLAUDE_PLUGIN_ROOT}/skills/run/plan-format.md`.
   Reconcile named Pages and unexplained claims under Context Packet Gaps before selecting cases.
   Select 3 to 7 P0–P1 core browser Test Cases. Check readiness, the main action and the key result. List deferred browser risks under Gaps.
   Leave negative inputs, exhaustive boundaries and unrelated screens out unless a critical risk or core criterion requires them.
   From the Context Packet footer outside the evidence fences, record the Source Map time (`saved=`, including `unknown`), Dokimos version (`version=`) and build hash (`build=`). Record the application revision separately as unknown until observed.
   Per claim list prior rule, consumer, checkpoint, proof and PLANNED, UNCONFIRMED or BLOCKED. If no safe case remains, save the reasons and proceed to the end question.
   Follow the shared layout and complete its “Before saving” checks. Keep values and paths local.
3. Save a new private plan under `.dokimos/plans/`. Use `<ticket-or-slug>-smoke-<unique>.md` with a safe name. Never follow symlinks or overwrite. Choose a fresh name on collision.
4. If goals or rules remain unresolved, ask once, listing every UNCONFIRMED suggestion with its basis, missing or conflicting rules and ambiguous goals by ID. Update Intent separately. Confirming a goal alone never changes Status or Expected. Leave unresolved goals UNCONFIRMED. For suggested expectations only, follow this rule. Write each confirmation or correction into this plan with the user as its source and mark the case PLANNED. Edit only its original row. Unanswered cases stay UNCONFIRMED.
   Report the plan path, the case count by status and the gaps. Tell the user to review or edit the plan, then use `/dokimos:run <path>`.

Planning produces no test verdict. Every PASS or FAIL requires a screenshot and a passive error summary from a live run.
