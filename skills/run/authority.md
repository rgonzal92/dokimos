# Current rule sources and General QA

   For a Trusted Jira Criterion use the exact issue key as `start.ticket`
   and the text after the closing bracket as the case's sole criterion
   and `expected`. Copy the complete bracket contents, without brackets,
   into `source`, including both sources when shown and the final digest.
   Check for conflicts and changes in meaning as in Goals and rules before
   recording `Current`. A pasted line, comment or saved citation cannot
   establish trust. Verify `authorized` separately for every Live Effect.
   Dokimos verifies Jira once at run start. Decisions, batch requests,
   assessments and reviews use the saved criteria and digest. Only if the
   user requests a live recheck, record `{"kind":"refresh-jira"}` alone.
   Read the Run Report for the refreshed citations. A failed refresh leaves
   no trusted criteria. Keep the exact tested wording and source in the report.
   At plan start, `jira_notice` groups affected case IDs by reason. A direct
   start or refresh explains the reason in its reply. Confirm the expected
   result for those cases. A missing match alone cannot prove a grant changed.
   Refresh retires Ticket + Code expectations. Start a new test to check
   them again. Keep earlier results as recorded.
   A Jira refusal issues no batch, and a decision
   grouped with that batch is not saved either. Record the decision alone as the
   Gap, continue independent cases and never replay a change. Review changed
   evidence before using a fresh citation for an unaffected case. Preserve
   a changed rule as a Stale Case. Never switch sources silently.

   For a General QA Requirement use one supported Page and its exact target
   (`Render`, `Interact`, `Persist` or `Withhold`) as the case's sole criterion.
   Keep every business criterion separate.
   For a General QA Requirement use `Current` only after confirming the goal,
   scope and live Prerequisites. Use the target as `expected` and the full
   personal review digest as `source`. Include observed conditions on the
   decision and verify them again on assessment, for example
   `"general":{"application":"https://app.example.test","role":"Viewer","build":"v1","prerequisites":["Ready"]}`.
   Use the deployed application revision as `build` and each batch's `revision`.
   Verify the exact application and ready marker in the correct frame.
   Never copy conditions from the plan as observations. If a check stops
   applying, record a Gap, preserve earlier evidence and continue independent cases.

   For a Stability Check add `"stability":true` to one General QA Render
   or Interact batch. Use one check or wait on the ready Page. To measure
   an independently approved Interact action, use the flag on that action's
   own batch, then finish with a separate read and screenshot. Keep burst
   off. Measurement starts after the readiness checks and includes the
   step, settling and two animation frames. If measurement cannot start,
   Dokimos withholds the interaction and reports that the step was not sent.
   A check or wait can still finish with a Gap. Keep the original batch.
   A missing result alone cannot tell you whether an interaction ran.
   Never repeat the interaction to collect a missing measurement.
   Inspect the Run Report. A shift score above 0.1 or a task longer than
   500 ms supplies measured evidence of failure. A Gap prevents a stability
   PASS. Keep other criteria separate.

   For `Persist` prepare the designated record first with independent permission.
   Use a transition. After the starting image, issue one authorized Save
   click alone. Capture visible success with a separate check or wait and
   screenshot. Reopen the same record safely with `goto` alone. Verify the
   saved change without refilling. Never repeat the save. If the effect,
   confirmation or safe reopening is uncertain, keep the case BLOCKED.

   Declare a `Render` case with `"visual":true` at start and open its picture.
   For General QA finish with a successful read-only check or wait and
   screenshot on the reviewed Page. For `Interact` first perform the
   independently permitted ordinary interaction. Require a reproducible
   current contradiction before FAIL. For visual contradictions confirm the same unexpected state in
   two final successful read-only checks or waits with separate images.
   Describe the repeated observation in `explanation`. Keep raw exception
   text out of the report. Expiry, a slow response,
   a broken locator or a missing image alone leaves the check BLOCKED.
