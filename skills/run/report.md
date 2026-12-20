# Run Report

After the Info-only Check, plan the full scope and start the record before browser access.
Use one fresh RUN (1–64 ASCII letters, digits, dot, dash or underscore, starting with a letter or digit).
Use the actual launcher paths throughout. Append each redacted JSON object with

`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" report RUN --record '<JSON>'`

Use JSON escape `\u0027` for apostrophes. Never include secrets, personal data,
field values or raw traffic. Keep each entry under 64 KiB and the run under 4 MiB. Stop immediately on
write failure. Never edit the record directly.

1. Start once. Use command `test` for ticket verification, `run` for a supplied
   plan, or `bug-hunt` for exploration. Include every case, even blocked or
   unselected rows. Select every case for ticket verification. Keep all original
   criteria and Pages independent of plan edits. Use an empty ticket for ticketless work.
   Link each case to the exact criteria and Pages it checks. For ticket
   verification include uncovered claims and affected Pages at the top level
   even if no case can run for them. Keep unresolved paths in `gaps`.
   For each `exclusions` entry name the candidate, cite the source and explain
   why it falls outside scope. Exclusions grant no coverage. The report lists
   selected case IDs per criterion and Page. Keep every unselected case intact.
   **Every entry in `gaps` or `questions` blocks the whole run.** Keep only
   unresolved evidence and scope there, including all Context Packet Gaps.
   Put verified facts, dates and setup details in the first decision note.
   The Dokimos build and application revision identify different systems.
   They never need to match each other. Keep an unknown application revision
   or a conflict with Deployment Evidence open.
   Put planned observations such as signed-in role, Agency and active filters
   in Prerequisites. Keep observed sign-in separate from the required
   role and Agency. Review each independently. Keep missing requirements open.
   Cite a verified sign-in in the decision note. If sign-in is known,
   ask only about the missing required role or Agency at the end.
   For a General QA Requirement use one supported Page and its exact target
   (`Render`, `Interact`, `Persist` or `Withhold`) as the case's sole criterion.
   Keep every business criterion separate.
   Use only the keys shown below for `start` and its cases. Omit `note` and
   `plan`. Every entry in a case's `criteria` or `pages` list must match a
   string in the corresponding top-level list exactly. Use unique entries
   and exact case IDs in `selected`. Put the plan path, build, approval and other context in the
   first decision's `note`. Set `"transition":true` on each case that compares
   before and after. Check the user's full rule before writing start.
   Include persistence across navigation (“same filters remain on return”)
   and a count that always uses the same snapshot (“unchanged across
   intervals”). Both require a fresh image in this case before the change.
   A label stating the rule cannot prove it holds across states.
   Use `false` for a single state only.

   Add `"protected":true` when a case needs a specific eligible record,
   a role-dependent control, a prerequisite flag or setting, or independent
   proof of hidden comparison inputs. Use the live checks in step 2.
   A displayed value, locally selected filter or returned row under test
   alone remains an ordinary check. Never require the expected result as
   a prerequisite. Every case still needs the initial identity and readiness
   review.

   Carry each Case Intent into `cases[].intent`. Include unresolved goals
   and rules by ID in `questions`. In the Test Plan example the user gave
   both for Submit, only a goal for Delete and neither for Cancel.

```json
{"kind":"start","command":"test","ticket":"ABC-1","criteria":["Submit visible"],"pages":["/items"],"cases":[{"id":"C1","intent":"CHECK BEHAVIOR","criteria":["Submit visible"],"pages":["/items"],"prerequisites":["Viewer"],"transition":false},{"id":"C2","intent":"REPRODUCE","criteria":[],"pages":["/items"],"prerequisites":["Viewer"]},{"id":"C3","intent":"UNCONFIRMED","criteria":[],"pages":["/items"],"prerequisites":["Viewer"]}],"selected":["C1","C2","C3"],"gaps":[],"exclusions":[],"questions":["Should Viewers see Delete in C2?","What is the goal for C3?","What should Cancel do in C3?"],"actions":[]}
```

2. Record each Attempt before acting. Increase attempt on a new Attempt.
   Include redacted reproduction steps, approvals, conditions, checkpoint and
   prior observations in note. Set authorized only for permitted actions and
   verified only after checking every prerequisite. Omit unknown fields.
   Verify identity and readiness first in a separate `Prerequisite` Attempt
   on the first selected case. Use `authorized:true` only
   for approved read-only access, `verified:false`, source for the setup
   requirement and expected for the role and Agency. Request a batch as in
   step 3 with revision `pending` if unknown. This Attempt never earns a verdict.
   Stop on identity mismatch. Only after visible verification start a new
   Attempt for the actual test, with fresh evidence.

```json
{"kind":"decision","case":"C1","attempt":1,"rule":"Prerequisite","note":"Open Items read-only to verify access","expected":"Viewer in Sample Agency","source":"Run prerequisites","authorized":true,"verified":false}
```

   **Live Prerequisites for protected cases.** Search within the authorized
   staging Agency first. Use read-only filters only where step 3 allows
   them. Prefer an existing suitable record. Verify the selected row, state,
   frame and unique ready marker in a fresh unfiltered Snapshot. A source
   condition or saved locator only suggests where to look. Inspect
   conditional controls with UI Checks. Never trigger them for discovery.
   Check the alternate state and authorized role separately. Check menus
   in their actual document after opening them safely.

   On each dependent decision supply `live`. For example, a fictional
   order uses `"live":{"route":"/items/:id","account":["#account","Sandbox"],"agency":["#agency","North"],"role":["#role","Viewer"],"ready":["h1","Orders"],"identity":[".order","Sample"],"state":[".state","Pending"]}`.
   Each pair names one CSS ID, class or tag and its exact visible public
   label. Use at most 20 distinct selectors. Keep account, Agency and role
   in the top document. Check `ready` and any `flags` and `settings` lists
   of pairs in the target document. For a frame include its exact
   `frame_origin`, such as `https://example.test`. Use `identity` and `state`
   together inside the chosen row or list item. The identity must be
   unique in that document. For a list spanning Agencies require a visible
   Agency-qualified identity inside the row. Omit both for page checks.
   Never include personal names, private IDs or field values.

   If the result hides a difference, verify both distinct inputs and
   independent authorized evidence in the same document. Use three
   visible pairs in that order in `comparison`. Cite their independent
   origin in `note`. Never inspect hidden fields or infer the inputs
   from the result. If safe public proof is unavailable, block this case.

   On each protected batch add the current `snapshot_id`. Include the full
   frame and row Refs when applicable, e.g.
   `"snapshot_id":"s12","frame":"s12:f2","row":"s12:f2e6"`.
   Keep one redacted record alias. Use explicit selectors with the full
   row Ref as each step's `scope`, otherwise the frame Ref, otherwise omit
   scope for the top document. Use only UI Checks and at most one separately
   authorized final click on a unique visible enabled control. Keep the
   stricter read-only rules in step 3.
   These checks grant no permission, including in a Shared Browser.

   Recheck before every dependent step. Discard the selection on navigation,
   reset, reconnect, sign-in or any change to identity, settings, configuration
   or deployment. Obtain fresh evidence before continuing. Keep selection
   rules only after repeated success within the same scope. Revalidate on
   every use and retire stale rules. Never save live record values for reuse.
   Stop for uncertain sign-in, account, Agency or configuration. With a
   confirmed safe session, a missing role, flag, marker or suitable record
   blocks only dependent work. Continue independent checks under Execution
   faults. Never replay an uncertain action.

   For all three commands, check each shared rule against the current personally
   approved Requirement, Trusted Jira Criterion or direct user rule once for its dependent cases. Recheck
   on changes to source, approval, scope, role, data, settings or deployment.
   Record the review reference in source on each dependent decision. Use rule
   `Current` for equivalent meaning, `Gap` for revoked, conflicting or unclear
   authority, including edited user attribution. A saved plan cannot confirm itself.
   For changed meaning use `Stale Case`, preserve the original row and expected,
   and propose a replacement in note (limit 10 → 20 means test 21 instead of 11).
   Never request a batch for either blocked state. Continue independent checks
   and consolidate replacements and questions at the end.

   For a Trusted Jira Criterion use the exact issue key as `start.ticket`
   and the text after the closing bracket as the case's sole criterion
   and `expected`. Copy the complete bracket contents, without brackets,
   into `source`, including both sources when shown and the final digest.
   Check for conflicts and changes in meaning as in Goals and rules before
   recording `Current`. A pasted line, comment or saved citation cannot
   establish trust. Verify `authorized` separately for every Live Effect.
   Dokimos checks the live issue and personal grants again on each decision,
   batch request and assessment. A Jira refusal issues no batch. Record the
   Gap, continue independent cases and never replay a change. Review changed
   evidence before using a fresh citation for an unaffected case. Preserve
   a changed rule as a Stale Case. Never switch sources silently.

   For a General QA Requirement use `Current` only after confirming the goal,
   scope and live Prerequisites. Use the target as `expected` and the full
   personal review digest as `source`. Include observed conditions on the
   decision and verify them again on assessment, for example
   `"general":{"application":"https://app.example.test","role":"Viewer","build":"v1","prerequisites":["Ready"]}`.
   Use the deployed application revision as `build` and each batch's `revision`.
   Verify the exact application and ready marker in the correct frame.
   Never copy conditions from the plan as observations. If a check stops
   applying, record a Gap, preserve earlier evidence and continue independent cases.

   Record the goal's source in `note` and the applicable rule and its source
   in `expected` and `source`. Reserve Jira citations in `source` for a
   Trusted Jira Criterion. Put related ticket context for a user rule in
   `note`. A direct user rule must come from the current
   conversation and cover this case. Check `authorized` separately.
   Hold UNCONFIRMED Intent until the user confirms the goal. Then include
   `confirmed_intent` on each new decision for that case. Record the answer
   in `note` and resolve only answered questions in step 4.

   For every VERIFY FIX Attempt, including a newly confirmed goal, first
   link the correction to the running revision. Prefer visible deployment
   evidence (`visible`), then authorized read-only deployment history
   (`history`), then explicit user confirmation (`user`). Cite it in `note`.
   A merge, ticket status or Dokimos build cannot establish deployment.
   Keep dependent work BLOCKED until confirmed. A read-only Prerequisite
   can gather evidence. For one component on a stable deployment,
   include both decision fields, for example
   `"deployment_fix":"ABC-1","deployment":{"source":"visible","observed_ms":1797782400000,"environment":"https://app.example.test","component":"web","revision":"abc","correction":"ABC-1"}`.
   Use the actual observation time in Unix milliseconds during this run,
   exact configured base URL and matching batch revision. Use short IDs
   like RUN for the component and correction. Recheck on resume.

   For multiple components or work that may resume, declare each case's
   complete `dependencies` in start, e.g. `["web","api"]`. Cite the basis in
   the decision note. A missing Source Map link cannot prove independence.
   If only part carries the correction, name that subset in `fix_components`,
   e.g. `["api"]`. Record a `deployment` before testing with reason `start`.
   Pause on resume or change and record a fresh one with reason `resume`
   or `change`. Include each running revision even during a partial rollout.
   Omit unknown components. Leave `correction` empty for unaffected parts.

   `{"kind":"deployment","reason":"resume","components":[{"source":"visible","observed_ms":1797782400000,"environment":"https://app.example.test","component":"web","revision":"abc","correction":""},{"source":"user","observed_ms":1797782400000,"environment":"https://app.example.test","component":"api","revision":"xyz","correction":"ABC-1"}],"checked":{"C1":{"source":"visible","observed_ms":1797782400000,"conditions":"Viewer in North"}}}`

   Include in `checked` only freshly observed or user-confirmed conditions
   per completed case. Include the full `live` markers when used. Start new
   Attempts after each deployment record. Use the first dependency's
   revision for batches. Give `conditions` and `checkpoint` on each decision,
   with `deployment_fix` for a correction. Omit the single decision
   `deployment` when using component evidence.

   Read the report for retained credit, safe rechecks and blockers.
   Recheck only with fresh read-only proof. Never replay a Live Effect for
   coverage. A failure stands on its revision. To supersede it, link the
   changed component to the correction and check the original expectation,
   record, conditions and checkpoint again. Keep both results and every Gap.

   For a confirmed expectation use `Current` with its reviewed source.

```json
{"kind":"decision","case":"C1","attempt":2,"rule":"Current","note":"User requested a behavior check. Viewer verified in Sample Agency. Read-only access allowed.","expected":"Submit visible","source":"User this run, item form","authorized":true,"verified":true}
```

   For a safe read-only suggestion use a separate decision. Supply the
   basis in `source` and proposed rule in `expected`. Set `conditions`,
   `checkpoint` and `revision` as separate nonempty strings on the decision.
   Each batch must use that exact revision. Hold its assessment until the
   end question. If the user confirms this exact rule in this run,
   reverify the context and include it in assessment,
   e.g. `"confirmation":{"expected":"No accessible Delete button","revision":"abc","checkpoint":"Item form","conditions":"Viewer"}`.
   Otherwise block or collect fresh safe proof in a new Attempt. Confirmation
   grants neither Intent nor permission for Live Effects.

```json
{"kind":"decision","case":"C2","attempt":1,"rule":"Suggestion","note":"User requested reproduction. Viewer verified. Read-only access allowed.","expected":"No accessible Delete button","source":"Similar form","authorized":true,"verified":true,"conditions":"Viewer","checkpoint":"Item form","revision":"abc"}
```

3. Check every proposed step before requesting a batch. `Suggestion` and
   `Prerequisite` allow only safe `goto`, `wait`, `check`, `scroll` and
   `field_state`. Never click, fill, select or press keys in either Attempt,
   even for a search, filter or tab. If another operation is needed, skip
   that batch and record the check as BLOCKED with the reason in a decision note.
   Continue safe independent reads. Never switch to `Current` to bypass
   these limits.

   Prefer batched UI Checks for routine assertions, e.g.
   `{"op":"check","target":"testid:save","value":"disabled"}`. Use lowercase
   visible, hidden, disabled, enabled, checked, unchecked, pressed, expanded,
   readonly, editable, `count=<N>` or exact visible `text=<expected>` outside
   fields. Never use `text=` on a dropdown or other form field. Use simple
   CSS only. Avoid attribute selectors. For labels use a listed Ref or named role.
   The values valid, invalid and retained require
   the exact non-sensitive control filled in this run.

   Immediately before **each** browser_act, request a batch with the verified
   application revision and a stable redacted record alias. Both use the
   same character and length limits as RUN. Copy the exact
   single-use ID it prints into top-level `run_id`. Never use the RUN name,
   invent an ID or reuse one. **Before sending, check every target and scope.**
   If any uses a short Ref or frame token, put `snapshot_id` beside `run_id`
   even for a selector, even if the previous call used that ID.
   A recovery Attempt stays read-only after success. Start a separately
   authorized Attempt before any click, selection, fill or key.
   Request one ID at a time. Keep the same RUN,
   case, Attempt and record for related batches. Never switch alias to bypass
   uncertain effects. Use the active Attempt number, here 1 for setup and
   2 for the C1 test. Finish its batches before the next decision. Capture
   the decisive checkpoint with screenshot=true on the final test batch.
   When a batch needs GraphQL evidence, include
   `"graphql_required":true` in its batch request. Missing or incomplete
   checks block that Attempt even if later traffic succeeds. Verify the
   intended operation independently. A count alone cannot identify it.
   The subset `graphql_during_load` cannot prove the required operation.
   Keep `frame_load_incomplete` blocked even if a later read succeeds.

```json
{"kind":"batch","case":"C1","attempt":1,"revision":"abc","record":"item1"}
```

   When opening a verified route with unknown frame scope, send **goto
   alone** with `snapshot=true`. Never append an unscoped heading wait.
   Replace BATCH_ID with the newly issued ID in each example.

```json
{"run_id":"BATCH_ID","steps":[{"op":"goto","target":"/items"}],"snapshot":true}
```

   Inspect the fresh Snapshot for the route, signed-in identity, Agency and
   visible frame containing the intended controls. If still loading, take
   a fresh Snapshot. Pass its `snapshot_id` with short Refs and frame tokens.

   Omit `steps[i].scope` for a Ref used as `target`, even in a frame.
   For a verified click, copy the listed Ref and ID from the same fresh
   Snapshot. Keep both `scope` and `find` out of the request.
   `{"run_id":"BATCH_ID","snapshot_id":"SNAPSHOT_ID","steps":[{"op":"click","target":"REF"}],"snapshot":true}`
   Use `scroll` alone with only `steps[i].scope` set to a frame or scrollable
   subtree Ref. For controls in table headers, rows or lists, verify the
   current record and use a fresh Ref. Never use `save_as` or an Intent
   Locator there. Reserve `save_as` for safe clicks, fills or selects on
   stable controls elsewhere.

   Omit top-level `scope` and `find` on every `browser_act`. Omit step scope for main-page
   selectors. Before choosing a frame after `find` or `scope`, get a fresh
   unfiltered Snapshot. Use only its Snapshot ID and listed tokens. Page
   through with the Cursor if needed. Verify each frame level.
   Copy only the frame token printed beside the iframe in that unfiltered
   Snapshot into each selector's `steps[i].scope`. Never infer it from a Ref.
   For an authorized framed selection, copy SNAPSHOT_ID and FRAME together
   before adding the selector and option. Use the actual verified values.
   `{"run_id":"BATCH_ID","snapshot_id":"SNAPSHOT_ID","steps":[{"op":"select","scope":"FRAME","target":"css:#time","value":"B"}],"snapshot":true}`

   After an action changes the view, confirm its effect and inspect a fresh
   Snapshot before using a dependent Ref in a new batch. Keep uncertain waits
   and checks out of the action batch. When a list and its details panel
   repeat text, avoid `text:`. Check each unique cell such as `role:cell:Open`
   in a new read-only batch for the same case and Attempt. Never replay the action.
   A row button can cover individual cells. **End the screenshot batch on
   the whole row** using its fresh Ref. With multiple tables in one frame,
   use the fresh row Ref from the intended table for the final visible check.
   A frame scope cannot select a table. Never add a speculative row selector
   after the required checks. Even a filtered view can show the same record
   in two tables. Use the listed row Ref under the right table heading.
   Verify row counts within the intended table using the complete Snapshot.
   Only for a single table with exactly one expected result, finish with
   `{"op":"check","target":"css:table tbody tr","value":"count=1"}`
   in its verified frame. Confirm each value is legible
   in the image. Keep obscured or unreadable claims BLOCKED.
   Resolve activity only with evidence explaining that event, such as an
   independent source matched to the observed state.

   With another fresh batch ID, wait for the unique ready marker there and
   check the intended control. Replace FRAME, SNAPSHOT_ID and the example
   selectors with the verified live values. Never change the assertion to pass.

```json
{"run_id":"BATCH_ID","snapshot_id":"SNAPSHOT_ID","steps":[{"op":"wait","scope":"FRAME","target":"role:textbox:Amount"},{"op":"check","scope":"FRAME","target":"role:button:Submit","value":"visible"}],"screenshot":true}
```

   Before a negative check, verify readiness and the exact scope. Use
   `hidden` for hidden or absent and `count=0` for zero matches. Use
   `unchecked` only for checkable controls. `pressed` and `expanded` have
   no negative forms. If the exact claim lacks safe proof, leave it BLOCKED.
   For example, check C2 separately for no accessible Delete button in
   the ready form. Hold its verdict and continue independent cases.

```json
{"run_id":"BATCH_ID","snapshot_id":"SNAPSHOT_ID","steps":[{"op":"wait","scope":"FRAME","target":"role:textbox:Amount"},{"op":"check","scope":"FRAME","target":"role:button:Delete","value":"count=0"}],"screenshot":true}
```

   For safe visual proof end the batch with a unique `wait` or UI Check and
   `screenshot=true`. Dokimos can center that target within the scroll limit
   and checks its visibility through the frames around capture.
   Reuse automatic failure captures. Keep original images private. Never request a
   picture with a Field State Check or replay a trigger for evidence.

   For comparisons, inspect the screenshot and verify every claimed value
   through the last required row of each table. One image suffices for a
   single state if it shows everything. Otherwise end a separate read-only
   batch on each missing table, region or row with `screenshot=true`. Keep
   the same case, Attempt and verified record. Scroll safely and inspect
   each new image.

   For a transition, capture both states in the same case and Attempt.
   Before any trigger, use only `check` or `wait` in the first batch with
   `screenshot=true`. Start from the current state without reloading.
   Finish any necessary authorized setup in an earlier Attempt. Even a
   selection before the first image invalidates transition proof.
   Recheck the start even if another case established it. Then make the planned change,
   e.g. choose a different interval or navigate away and back. Check and
   capture the final state.
   Inspect both images. If either is missing, mark the case BLOCKED.
   Never replay the trigger to replace evidence.

   When the rule includes keeping a filter or typed value, verify the
   original non-sensitive field after returning. Use a UI Check such as
   `{"op":"check","target":"role:searchbox:Search","value":"retained"}`
   with the live selector, frame and Snapshot ID. This compares privately
   with the value filled earlier in this run. Never read it back or refill.
   Matching rows cannot prove retention. If the check is unavailable,
   keep the field claim BLOCKED and preserve independent list evidence.

   For `Persist` prepare the designated record first with independent permission.
   Use a transition. After the starting image, issue one authorized Save
   click alone. Capture visible success with a separate check or wait and
   screenshot. Reopen the same record safely with `goto` alone. Verify the
   saved change without refilling. Never repeat the save. If the effect,
   confirmation or safe reopening is uncertain, keep the case BLOCKED.

   For an intermittent symptom, plan independent Attempts before testing.
   Follow `${CLAUDE_PLUGIN_ROOT}/skills/run/intermittent.md`. Repeating a
   check against one unchanged sample cannot verify an intermittent fix.

   For planned repetitions of one nonvisual UI Check, keep the same case,
   Attempt, conditions and record. Use one check per fresh batch. Request
   `screenshot=true` on the first and final verification of each sequence,
   even after a separate navigation or wait batch. In between, omit
   it only for identical checks on the same connection. Dokimos retains
   each observation and captures changes in target, accessible state or
   passive activity. Stop on unexpected effects. Assess the whole sequence
   once, including every failure. A final success cannot erase a mismatch.

4. Assess the actual test after its last observation, holding suggestions
   until confirmation. Use the exact last batch ID in `batch`.
   Use only this case's images from one Attempt, record alias, Dokimos build
   and application revision. Inspect each image for the claimed state. A path
   alone proves nothing. Verify both images for a transition and every required
   row of every table for a comparison.
   Never fill gaps from a Snapshot or report off-screen values as observed.
   Set `"decisive":false` for cropped or missing proof, a missing interval,
   a partial action or an uncertain state.
   Use match, contradiction or uncertain. A failed UI Check alone cannot
   establish contradiction. Include explanation only when evidence accounts
   for every unexpected count. Never replay for missing proof.

```json
{"kind":"assessment","case":"C1","attempt":2,"batch":"BATCH_ID","actual":"Submit visible","conclusion":"match","decisive":true}
```

   For General QA finish with a successful read-only check or wait and
   screenshot on the reviewed Page. For `Interact` first perform the
   independently permitted ordinary interaction. Require a reproducible
   current contradiction before FAIL. Confirm the same unexpected state in
   two final successful read-only checks or waits with separate images.
   Describe the repeated observation in `explanation`. Keep raw exception
   text out of the report. Expiry, a slow response,
   a broken locator or a missing image alone leaves the check BLOCKED.

   Before assessment, follow Recording Findings in
   `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md`. Set `finding` and
   `match_basis` only for a confirmed existing ID. Put the observed symptom
   in `actual`. Use the decision's `checkpoint` and `conditions` fields and
   keep the redacted reproduction steps in `note`. Save the Finding after
   assessment with the final batch ID. For incidental observations,
   assess the case expectation separately. Set `relevance` to `unrelated` with
   cited `exclusion` evidence or `unknown` when unclear. Unknown relevance blocks
   PASS. When the same check exposes more defects, include `incidentals`
   as separate redacted strings with each ID, match basis and Exclusion.
   Leave uncertain symptoms separate and use unknown for unclear relevance.
   Use `cause` only with separate `independent_evidence`.

   When `browser_reset` prints `reset_id`, record its counts once outside cases.
   Replace `RESET_ID` and the example counts with the exact ID and counts printed
   together in that reply.
   `{"kind":"review","reset_id":"RESET_ID","counts":{"unassigned_http":1}}`
   Never invent an ID or repeat a reset for evidence. Never copy counts
   from a saved batch.
   Include `evidence` only when every count is explained. Keep Shared Browser
   prior activity separate in a decision note. Omit `counts` and `reset_id`
   when resolving an existing Gap. Review every Attempt, including Prerequisites.
   Keep late HTTP errors outside the next Test Case. The recorded status
   and opaque endpoint help identify the request but cannot establish cause.
   For Gaps such as `console in BATCH_ID` or `unassigned_graphql in BATCH_ID`,
   resolve only the exact entries in the
   rendered report that independent evidence explains. Cite that evidence.
   A clean later batch cannot explain earlier activity. For resolved Gaps
   and questions use their exact original text and cite the answer, e.g.
   `{"kind":"review","resolved":["Which role?"],"evidence":"User confirmed Viewer"}`.

5. Revisit every initial Gap and question before the final report. For a
   previously unknown fact now directly observed, record a review with its
   exact text and the batch ID that proves it. A displayed setting cannot
   establish its source. An observed role cannot supply a required role or
   permission. Preserve unresolved scope, coverage and conflicting evidence.

   Omit `--record` and its argument to render Markdown for recovery or the final
   response. Report its totals and verdicts unchanged. Only test grades a ticket.
   State observed limits for hunts. Do not rerun actions or update Findings
   when rendering. Read legacy Markdown directly without regrading.

## Preparing a Designated Test Record

Use this only if an authorized, complete read-only search found no suitable
staging record. Use existing data first. A partial list cannot establish
absence. For a missing condition or record-specific setting, require a row
the user designated or an agreed selection rule identifies. Confirm the
intended change, every Live Effect and cleanup first. Unknown effects or
uncertain designation block preparation. Never automate permission, security
control or production changes.

Use a separate `Preparation` decision with the protected case's `live`
markers, including unique `identity` and original public `state`. Cite the
designation in `source` and search, change, secondary effects and cleanup in
`note`. Set `verified` and `authorized` only after checking the prerequisites
and approved scope. Set `expected` to the intended state. For example,
add this object inside `live` for a designated draft order.

`"prepare":{"record":"sample","designation":"user","button":"Save","effects":["save","send"],"after":"Pending","cleanup":"restore"}`

Use `designation` of `user` or `rule`. List each distinct effect from
`save`, `create`, `edit`, `send`, `command` and `delete`. Use `cleanup` of
`restore`, `manual` or `none`. Include the reason if no cleanup is needed.
No decision, plan, expectation or designation grants permission. Only
the matching Standing Approval can cover routine staging saves, creates
or edits. Shared Browser has none. Request the protected batch for that
record. If permission is missing, finish independent work and ask once for
all missing decisions. Show the exact target, effects and cleanup with each
digest. Only the user may add approved digests, one per line, to
`~/.local/share/dokimos/effects.allow` (owner only, mode 0600). Recheck
all conditions before requesting a fresh batch for unstarted work.

Use one click alone on the exact `role:button:Save` or other named button
with the full current row Ref as step scope. Omit burst. Dokimos checks
the resulting visible state in that row. No verdict comes from preparation.
Recheck dependent conditions in fresh Attempts. For authorized cleanup
make a second Preparation on the same case, record and revision. Include
`"restore":"ORIGINAL_BATCH_ID"` in `prepare`, use the confirmed state as
the starting state, target the original state and use `"cleanup":"none"`.
Name the actual button and effects. Require separate personal approval.
Never infer deletion or automatically undo or repeat a change. On conflict,
interruption or missing confirmation preserve the redacted reference and
outstanding cleanup. Apply all existing stops.

## Shared settings

Automate only a public On/Off display setting on staging. Require the user
to confirm the application's contract before approving each effect. Its
server must reject stale versions at write time, advance the version by
one without reuse, and return a unique receipt for this operation only on
success. A visible value or version alone cannot establish this. If unsure,
leave it unchanged. Never automate production, permissions or security
controls. No Standing Approval applies.

List the setting alias in each dependent case's `shared` array at start.
Use Preparation above with user designation, a visible `ready` label
containing “Staging”, the setting name as `identity`, and its original
`state`. Show the exact Agency, name, change, version and cleanup for
approval. For example, for Compact rows currently Off, add this to `prepare`.

`"shared":{"protection":"staging-display-cas","version":["#version","v7"],"receipt":["#receipt","initial"],"operation":"apply"}`

Require one visible row button named `Compact rows On v7 apply` with that
exact text, value, version and application-issued operation ID. Use only
public labels, save or edit effects and `cleanup` of `restore`. Verify
`setting_result` and recheck all four markers in `live.settings` for every
dependent action. For a separately approved restore use the verified version
and receipt and a new operation ID. Recheck prerequisites after either
change. On conflict or interruption keep the batch reference for manual
recovery. Never retry. Continue independent cases unless a stop applies.

## Read-only recovery

Render `report RUN` without `--record`. Confirm the failed batch ID and
its recorded error. A zero step count or timeout message alone proves
nothing. Apply all stop rules first, including Execution faults below.

- `preflight` confirms rejection before any step. Correct only the rejected
  read-only request. On a blank tab start with goto alone only when no
  navigation began. If a check-only batch reports several matches, verify
  `preflight` in the report before trying a fresh Ref. A partial batch
  with an execution error stays locked.
- `wait_timeout` permits a corrected read on the current page. Preserve the
  failure capture and completed steps. Never repeat goto or any trigger.
- `cropped` means a completed read-only check or wait saved an image that
  could not show the whole target. Use separate read-only checkpoints on
  the same verified record. Never replay the trigger.

For each of these errors, preserve the failed Attempt as BLOCKED. Record the fault
and its basis. With verified continuity take one fresh Snapshot on an open
page. Recheck sign-in, Agency, route, record and frame. Keep the same case
and record alias, increase `attempt` in a new decision and request a new
single-use batch ID. For targeting errors, correct the scope or Snapshot ID
once. Keep the assertion unchanged. Use only permitted read-only steps until
successful. **End that Attempt before acting.** For example, after a
rejected read in Attempt 1 and a successful correction in Attempt 2,
verify Prerequisites and record a new authorized decision for Attempt 3.
For a transition, capture the starting state again in Attempt 3 using
checks or waits before navigating. Keep both images in Attempt 3.
If the trigger may already have run, stop. Never bypass a locked record
or replay uncertain actions.

## Execution faults

Stop after three consecutive distinct cases blocked by the same confirmed automation or environment problem. Count repeated Attempts once. PASS or confirmed FAIL resets the count. Continue safe independent checks across a shared defect. Pause on unclear causes.

Record execution problems before the next Attempt using the same launcher and `report RUN --record` with single-quoted JSON such as
`{"kind":"fault","case":"C1","attempt":1,"category":"automation","cause":"missing-list","basis":"Snapshot lacks required list selector"}`. Use a stable cause ID and independent evidence. Similar wording or a failed UI Check alone proves no cause. Use automation or environment for confirmed shared faults, safety for immediate stops when storage is safe, independent for isolated blocks. For unknown causes record unknown and pause until investigated, then append the confirmed classification for that Attempt. Never replay uncertain actions.

## Browser safety and evidence

Continue step 3 of the run or hunt after setting scope and checking approvals.
Follow steps 4 and 5 below for browser work. The numbered steps above describe recording.

   Stop immediately for sign-in, account, Agency, browser start, project or ownership, build or version mismatch or report-saving problems. Apply Execution faults in `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md` before continuing. Never probe ownership with status. Repeat the Info-only Check on reconnect before page work. It reports configured mode and page state: `none`, `blank`, `open` or `unknown` (shared).
   If settings may have changed while connected, mode is unclear or a required update is uncertain, stop before page access or reset. Warn that disconnecting or closing tabs can lose drafts and session-only sign-in. Let the user save work. Offer one approved /mcp reconnect. Recheck doctor, tools and build. Stop on refusal, unsupported mode or doubt. Never reset for this check.
   On first use, `/clear`, conversation switch, reconnect or uncertain continuity discard old refs, screenshots, approvals and cached results before choosing a path. Stop if strict isolation is required. Record first expiry signal and time, idle or active, steps_completed and whether an action may have started. Keep unknowns explicit. Block interrupted work and never replay. **Recovery only.** On repeat expiry stop for /dokimos:setup. On verified expiry run one live check without asking. Expiry already released the profile. In known temporary mode ask before replacing tabs or losing drafts, then use `browser_reset` with `reload_auth=false` only if needed for release. Check while free. Shared: this only detaches. Check while idle.
   `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" auth status --live`
   On VALID restore once with `reload_auth=true` instead of an ordinary start and continue. On errors, disagreement, BUSY, LOCK_PRESENT, MISSING, EXPIRED or restored tabs stop for /dokimos:setup. Never retry or force release.
   **Ordinary start.** Never run setup or check status solely for a new task, restart or `/clear`. In the same verified conversation on the unchanged connection, including `/compact`, continue without reset. After compaction reload tool definitions before page work. On schema errors check required op and scope syntax, refresh definitions and take a fresh snapshot only with verified continuity. Never reset or replay for schema recovery. For a new connection choose by mode. Shared: take a fresh snapshot and verify sign-in and Agency. Never reuse old refs or approvals. Never reset, run setup or check live solely to reconnect.
   **Default on first use or broken continuity only.** An empty chat proves nothing. Read page state from this conversation's Info-only Check. On `open` never inspect the prior page. Warn that closing all managed tabs can lose drafts and session-only sign-in. Ask once for permission. Stop on refusal. On `blank` with `profile=owned` continue without reset or live check. This connection holds the Saved Profile lock. On `none`, temporary `blank` or approval use `browser_reset` with `reload_auth=true` once before any ordinary snapshot, action or navigation. Never ask for `none` or `blank`. `unknown` means shared: take the shared path. Expect one blank tab. Site data can persist.
   **All paths.** After reset compare the build with the Info-only Check. Stop on start or reset failure, build mismatch, BUSY, LOCK_PRESENT or restored tabs. Never remove locks, force closure or retry without a state change. For BUSY, LOCK_PRESENT, MISSING, EXPIRED or restored tabs use /dokimos:setup. Record counts from before the run once outside cases. Never use them for verdicts or replay. With none or only `unassigned_graphql` proceed unless blocked. For popups including `unassigned_popup_blob_seen`, downloads, other counts or incomplete results at the start of a conversation pause and ask before page access. After the run's own popup reset note the popup beside the blocked case and continue.
   After reset, login, expiry, switch or fresh start verify visible sign-in and active selection on the approved site before protected work. Stop on wrong account. On a login prompt follow expiry guidance. With a Standing Approval and another Agency selected, choose the named Agency by its exact unique visible name, re-read the screen and confirm it. Stop if it is missing, duplicated or uncertain. Without one, stop for personal correction or ask the user to authorize one exact unique visible choice. Re-read independently. Never replay or count-match selection. Cached controls prove no identity. Keep IDs local.
   Never edit counted.allow. Click a numbered button such as "3 Pending" once from a fresh Snapshot ref without save_as. Saved numbered buttons need personal approval via /dokimos:setup. A denial blocks the case. Never bypass it. Never enroll records, inputs or Agency choices.
4. Keep one agent and tab. Await one browser call at a time, including reset and snapshot. In a partial batch (`steps_completed` below the steps sent), only `check_failed=true` signals a UI Check assertion failure. Record it and continue remaining read-only Test Cases on the same record only if all actions completed with confirmed effects. For a rejected read-only request, wait timeout or cropped checkpoint, follow Read-only recovery in `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md`. Any other partial batch or failed, incomplete or unconfirmed action (including a skipped action) blocks every case on the same record. Never replay a completed click. Continue with other records. Unless stopped for /dokimos:setup, end in default mode with `browser_reset` with `reload_auth=true` as the last browser call, without asking.
   Use 1–20 ordered `browser_act` steps. Use visible navigation or unscoped `{"op":"goto","target":"/sample"}` with a verified path. Never guess routes. Verify Prerequisites in a separate first Attempt. Before each batch, follow step 3 in `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md` for allowed steps, UI Check values, Refs, frame scope, `save_as` and checkpoints.
   Recheck Agency and readiness after navigation. Ignore transient states. After view changes wait for readiness before a fresh snapshot. Before each browser_act request a fresh single-use batch ID from report. Copy it exactly into run_id. Never read back form values.
   On `browser_act` use `snapshot=true` alone for a new tree. **Never add top-level `find` or `scope` to `browser_act`.** Use a separate `browser_snapshot` (55 lines) to scope to a known subtree or use find for a literal role or label. After filtering, take an unfiltered `browser_snapshot` before acting. Discard earlier scopes. Check the whole page for outer panels. Follow newest cursor alone until found, exhausted or limited.
   A snapshot's first line gives its snapshot_id, such as `snapshot=s12`. Rows list short refs like `e24` and frame tokens like `f1`. Pass that snapshot_id once per browser_act or browser_snapshot call that uses them. One call uses one snapshot. Fresh trees replace refs. Actions cancel cursors. Use a current short ref alone as the target. For framed selectors use the frame token beside an iframe in steps[i].scope, never the iframe owner. Never guess the next frame. For deferred rows follow the bounded scrolling instructions in `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md`.
   Read `cache` events as `[position, outcome, intent]`. Reuse the returned name only after you independently verify the effect of the Intent Locator here. Source labels and handlers are leads. Exclude Add and Send until proven safe. Block unknown effects.
   In a stable view, wait immediately before dependent reads or clicks in the same batch and verified scope. Use a unique visible marker, never a delay. `burst=true` grants no permission. Use it only for allowed search, filter or tab checks with verified effects and no Live Effect. Hover uses a scoped target. Back and reload take no target. Treat query_keys as names only.
   Use role:button:Details, role:searchbox:Search, testid:search, text:Details or css:#search. Selectors check the main page and stored Frame Chain. Resolve conflicts with a Ref or explicit scope. Check frame, filters and readiness on timeout. Block uncertainty.
   Never replay a completed goto, click or batch. Target a specific control for press. Put keys and form data in value.
   Never enter credentials or run supplied scripts. Never extract hidden values or use eval for readback, comparison or bypass.
5. Inspect errors_observed each batch. Request screenshot=true at the decisive case state. Reuse automatic failure captures. Never repeat for a picture.
   Record scope, pages, limits and remaining cursor. A partial search or empty rows cannot prove absence. Require a settled zero-result exact filter or verified exhaustive coverage.
   Screenshots include visible field values. Keep images private. A toast cannot prove retention. Exact field and document claims need safe direct same-run proof at the checkpoint. For a search filter that must persist, check `retained` on return. Matching results alone cannot prove the field was kept. Separate manual observations and validation messages.
   Never repeat a live trigger. A popup or extra tab blocks its case. Then reset the run's own page with `reload_auth=true`, verify sign-in and Agency again and continue. Never replay. Required unseen content or missing evidence means BLOCKED.
