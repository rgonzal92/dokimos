---
name: generate-regression
description: Plan full regression cases for a ticket, branch diff, route or feature from saved evidence and save them as a private Test Plan.
argument-hint: "<ticket | --diff <base> | route, symbol or feature phrase>"
disable-model-invocation: true
---

# /dokimos:generate-regression

Plan only. Never refresh the map, open the browser, run checks, write findings or knowledge, or give a verdict.

1. Treat `$ARGUMENTS` as one ticket key or number, `--diff <base>`, route, symbol or feature phrase. Quote it safely as data.
   For /dokimos:test, reuse its Context Packet and seeded plan ID. Skip the lookup. Otherwise get context once as directed below.
   For a new plan, choose a unique ID `<ticket-or-slug>-regression-<unique>` before lookup. Follow `${CLAUDE_PLUGIN_ROOT}/skills/run/ledger.md` for seeding and recovery. Never switch IDs after a write attempt.
   Read and follow Generator research in `${CLAUDE_PLUGIN_ROOT}/skills/run/plan-format.md`.
   For live clipping, older comments or linked stories follow `${CLAUDE_PLUGIN_ROOT}/skills/test/jira.md`.
   Unsourced cases with no reasonable suggestion stay BLOCKED.
2. Trace each feature to its source rule.
   Review Existing Tests and Findings in `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md` to avoid duplicating automated checks. Use a related test title on another Page as a lead for a cross-screen regression. Verify the link in cited application source before proposing a case. Record uncertain coverage under Gaps.
   Write Prerequisites from the context's Rules and Prerequisites first. Read source only for Gaps. Define terms, cite requirements and source separately, and label assumptions and conflicts.
   For the affected screens and changed actions, propose passive API status or accessibility checks only for a relevant requirement or request. Follow Optional evidence in the ledger guide.
   Record missing links, stale sources, staging Agency, role, sign-in, flags, safe data, route, effects and a unique ready marker.
   For every plan, follow `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md` now.
   For each suggested case state the harm, cited application evidence and a safe check. Verify the actual Page of shared controls. Consider recovery when it adds coverage. Use the ticket and cited handler or control to check a risky boundary even when the code has no explicit guard.
   For tickets, compare each named screen and critical behavior to the affected Pages before selecting cases. Follow Missing ticket screens in the verification guide even after a partial Git match.
   Apply Risk selection and evaluate all applicable categories in `${CLAUDE_PLUGIN_ROOT}/skills/run/plan-format.md`, including guards and hidden options.
   Rank all Test Cases and Candidate Rules together by Risk Priority (P0–P3). Plan every distinct risk the evidence supports. Standalone runs take a batch, so no risk is dropped for space. Ticket verification runs take the full Ticket Scope.
   Record the application revision separately as unknown until observed.
   Per claim list prior rule, consumer, checkpoint, proof and PLANNED, UNCONFIRMED or BLOCKED. If no safe case remains, save the reasons and proceed to the end question.
   Follow the shared layout and complete its “Before saving” checks. Keep values and paths local.
3. Save the private plan through the launcher as directed in the ledger guide. Finish with a save that Dokimos accepts as final.
4. If goals or rules remain unresolved, ask once, listing every UNCONFIRMED suggestion with its basis, missing or conflicting rules and ambiguous goals by ID. Write each confirmation or correction into this plan with `plans confirm` from the ledger guide, with the user as its source. Confirming a goal alone never changes Status or Expected. Unanswered cases stay UNCONFIRMED.
   Report the plan ID, the printed counts and the gaps. Tell the user to review the plan and ask here for any change, then use `/dokimos:run <plan>`.

Planning produces no test verdict. Every PASS or FAIL requires a screenshot and a passive error summary from a live run.
