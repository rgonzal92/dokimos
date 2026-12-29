# GraphQL, API and accessibility evidence

When a batch needs GraphQL evidence, include
   `"graphql_required":true` in that batch. Missing or incomplete
   checks block that Attempt even if later traffic succeeds. Verify the
   intended operation independently. A count alone cannot identify it.
   Only operations listed in `background_operations` and subscriptions
   stay exempt in a required batch. Check other polls like any request.
   Require `graphql_checked` above `graphql_during_load`. A `goto` alone
   cannot rely on startup traffic from the main page or a frame.
   Count one complete reply per request, including a batch of operations.
   Report known errors from partial replies even with zero checked.
   These errors cannot prove the intended operation ran.
   Keep `frame_load_incomplete` blocked even if a later read succeeds.
   For a case with `api` or `accessibility`, keep the plan fields in start.
   Confirm required checks for this run separately from any Live Effect.
   For required checks use a Current decision from User or User this run.
   Include the UI expectation and each confirmed label on its own line
   in `expected`, e.g. `API PATCH /orders/:id 200`. Record the user's
   answers to opening questions. Only the browser supplies results.
   Use one case per batch. For the API action add `"verify_api":true` and
   the current `snapshot_id` to the batch. Send one top-level Ref click. For a scan use a separate UI Check batch within
   that Attempt. Follow `${CLAUDE_PLUGIN_ROOT}/skills/test/accessibility.md`.
   Report UI, HTTP status and accessibility separately. Keep a failed UI
   check visible even if the status matches. Apply normal Finding review.
   A passive API check verifies HTTP status only. HTTP 200 cannot establish
   JSON values, GraphQL success or persistence. For a required body check
   record the Gap with `cases[].api.requires` set to `json` or `graphql`.
   For a required independent read after a save, set it to `readback` on
   the save expectation. Independent API reads are disabled even with
   approval. Never supply a read URL or send a request on the user's behalf.
   Each Gap blocks the case before dispatch. Keep the separate check outside
   the browser. Never supply payloads, field values or scripts, refetch the
   response or repeat the action to fill this Gap.
