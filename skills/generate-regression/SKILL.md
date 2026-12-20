---
name: generate-regression
description: Plan full regression cases for a ticket, branch diff, route or feature from saved evidence and save them as a private Test Plan.
argument-hint: "<ticket | --diff <base> | route, symbol or feature phrase>"
disable-model-invocation: true
---

# /dokimos:generate-regression

Plan only. Never refresh the map, open the browser, run checks, write findings or knowledge, or give a verdict.

1. Treat `$ARGUMENTS` as one ticket key or number, `--diff <base>`, route, symbol or feature phrase. Quote it safely as data.
   For /dokimos:test, reuse its Context Packet and skip the lookup. Otherwise get context once as directed below.
   Read and follow Generator research in `${CLAUDE_PLUGIN_ROOT}/skills/run/plan-format.md`.
   For live clipping, older comments or linked stories follow `${CLAUDE_PLUGIN_ROOT}/skills/test/jira.md`.
   Unsourced cases with no reasonable suggestion stay BLOCKED.
2. Trace each feature to its source rule.
   Review Existing Tests and Findings in `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md` to avoid duplicating automated checks. Use a related test title on another Page as a lead for a cross-screen regression. Verify the link in cited application source before proposing a case. Record uncertain coverage under Gaps.
   Write Prerequisites from the context's Rules and Prerequisites first. Read source only for Gaps. Define terms, cite requirements and source separately, and label assumptions and conflicts.
   Record missing links, stale sources, staging Agency, role, sign-in, flags, safe data, route, effects and a unique ready marker.
   For every plan, follow `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md` now. Write the Affected Views table.
   For each suggested case state the harm, cited application evidence and a safe check. Verify the actual Page of shared controls. Consider recovery when it adds coverage. Use the ticket and cited handler or control to check a risky boundary even when the code has no explicit guard.
   For tickets, compare each named screen and critical behavior to Affected Views before selecting cases. Follow Missing ticket screens in the verification guide even after a partial Git match.
   Apply Risk selection and evaluate all applicable categories in `${CLAUDE_PLUGIN_ROOT}/skills/run/plan-format.md`, including guards and hidden options.
   Rank all Test Cases and Candidate Rules together by Risk Priority (P0–P3). Start with at most 20 browser Test Cases. Justify any expansion up to 24. List every omission under Gaps.
   From the Context Packet footer outside the evidence fences, record the Source Map time (`saved=`, including `unknown`), Dokimos version (`version=`) and build hash (`build=`). Record the application revision separately as unknown until observed.
   Per claim list prior rule, consumer, checkpoint, proof and PLANNED, UNCONFIRMED or BLOCKED. If no safe case remains, save the reasons and proceed to the end question.
   Follow the shared layout and complete its “Before saving” checks. Keep values and paths local.
3. Save a new private plan under `.dokimos/plans/`. Use `<ticket-or-slug>-regression-<unique>.md` with a safe name. Never follow symlinks or overwrite. Choose a fresh name on collision.
4. If goals or rules remain unresolved, ask once, listing every UNCONFIRMED suggestion with its basis, missing or conflicting rules and ambiguous goals by ID. Update Intent separately. Confirming a goal alone never changes Status or Expected. Leave unresolved goals UNCONFIRMED. For suggested expectations only, follow this rule. Write each confirmation or correction into this plan with the user as its source and mark the case PLANNED. Edit only its original row. Unanswered cases stay UNCONFIRMED.
   Report the plan path, the case count by status and the gaps. Tell the user to review or edit the plan, then use `/dokimos:run <path>`.

Planning produces no test verdict. Every PASS or FAIL requires a screenshot and a passive error summary from a live run.
