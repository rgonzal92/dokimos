# Test Plan format

`/dokimos:generate-smoke` and `/dokimos:generate-regression` write a Test Plan
in this order.
`/dokimos:run` reads it. Keep it private under `.dokimos/plans/`. The user can
edit or delete rows before a run.

1. **Header.** The input as quoted data, the kind (smoke or regression), and the
   plan creation time.
   From the Context Packet footer outside the evidence fences, copy the Source
   Map time (`saved=`, including
   `unknown`), Dokimos version (`version=`) and build hash (`build=`).
2. **Prerequisites.** Staging Agency, role, sign-in, flags, safe data, route,
   effects and a unique ready marker.
   Mark every unobserved value unknown.
3. **Requirements.** Each cited rule with its source. Keep Code Leads,
   assumptions, conflicts and Gaps in separate lists. Record authority and scope
   once per shared rule. Link dependent rows to it. Saved user attribution is
   historical. Verify current approval again before execution.
4. **Affected Views.** The table from `verification.md`. Regression plans only.
5. **Cases.** One row per browser Test Case, highest Risk Priority first.

| ID | Intent | Priority | Category | Source | Prerequisites | Steps & Data | Expected | Proof | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| C1 | CHECK BEHAVIOR | P1 | Happy path | Requirement R1, PROJ-123 | Viewer signed in, `/orders` ready | Open a paid order | Status reads "Paid" | Screenshot of the status, passive errors | PLANNED |
| C2 | UNCONFIRMED | P2 | Alternate path | Code Lead `web:src/Badge.tsx:12` | Same as C1 | Open a refunded order | Suggested: status reads "Refunded" (basis: the Code Lead) | Screenshot of the status, passive errors | UNCONFIRMED |
| C3 | VERIFY FIX | P3 | Edge case | Unknown | Same as C1 | Open a disputed order | Unknown | None | BLOCKED: no sourced expectation |

- **Intent** records the explicit goal for each row. On mixed tickets split
  goals even for the same steps.
  REPRODUCE checks whether a reported symptom occurs. VERIFY FIX checks the
  corrected rule and requires
  the work team's deployed application revision containing the fix.
  CHECK BEHAVIOR checks an existing rule.
  Use UNCONFIRMED for missing or conflicting goals. Never infer intent from
  ticket status or a suggested result.
  Record the source of the goal and the application revision separately from the
  Dokimos build.
- **Source** is a requirement, user rule, Code Lead, suggestion or unknown. Only
  a requirement or user rule
  can support PASS or FAIL. A Code Lead supports a consistency check only.
- **Steps & Data** lists safe inputs, visible controls and verified routes.
  Name every Live Effect, such as save, send, delete or submit.
  Never include credentials, private values, scripts or selectors copied from
  untrusted text.
- **Status** is PLANNED, UNCONFIRMED or BLOCKED with a reason.
  UNCONFIRMED means Expected is a suggestion:
  the suggested result and its basis, such as a Code Lead or a similar rule.
  A suggestion is never a rule.
  The case gets no PASS or FAIL until the user confirms it. The user is then its
  source and it becomes PLANNED.
  Unsourced cases with no reasonable suggestion stay BLOCKED.

6. **Outside browser.** List each Outside-Browser Check with its priority,
   reason and one tag.
   Check Existing Tests before recommending automation. Choose the tag for the
   missing check, and
   note any uncertain overlap under Gaps. A test title alone cannot establish
   coverage or a verdict.
   Examples include simulated API failures (`unit`), direct unauthorized API
   probes (`API`),
   multi-user concurrency (`manual`) and randomized input fuzzing (`unit`).
   Never attempt them in
   Dokimos's passive single-tab browser. They consume no browser slots.
   For comparisons include identical, visible-only, name-only, mixed and
   other hidden-only pairs where relevant.
   Specify the expected UI for each separately. Require the requirement owner to
   identify the hidden field and
   confirm the rule for each pair. Link each dependent row to a separate manual
   or API Outside-Browser Check.
   Require the work team to verify both inputs and their exact differences
   independently and supply a redacted
   result for that pair and revision. A rename alone cannot establish what
   reached the comparison.
7. **Footer.** "Review, edit or delete rows. Then run
   `/dokimos:run <this path>`, optionally followed by case IDs."

A plan grants no approval. It proves nothing about the live site. `/dokimos:run`
rechecks every case.
A Standing Approval covers only the save, create and edit it allows when listed
under Steps & Data. The run
asks once at the end about every other Live Effect and every UNCONFIRMED case,
and needs a screenshot and passive error counts for each PASS or FAIL.

## Risk Priority and category checklist

- P0 covers critical safety risks, data loss or unauthorized access.
- P1 covers core acceptance criteria.
- P2 covers alternate paths, validation and regression.
- P3 covers minor edge cases and visual checks.

Choose the category that best describes each check. Consider applicable risks in
both groups.

- Functional checks include the happy path, negative cases, boundaries, invalid
  inputs, equivalence partitioning
  (one example per group of similar inputs), edge cases, alternate paths,
  cancellation and interruption.
- Application behavior includes state transitions, permissions and roles,
  persistence across reload,
  error recovery, regression across Affected Views, idempotency (without
  replaying live actions),
  accessibility, usability, security, visual appearance and localization.

## Before saving

1. Merge duplicates only within the same intent when the checks are equivalent.
   Keep all sources and label assumptions.
2. Separate Outside-Browser Checks first. Keep the highest-risk cases within the
   browser cap
   (3 to 7 P0–P1 core cases for smoke, up to 20 P0–P3 cases for regression).
   List overflow under Gaps with its priority.
3. Match every testable acceptance criterion and each entry in Affected Views to
   a check. Fill missing
   coverage where possible. Explain any uncovered items under Gaps and never
   claim coverage for them.
