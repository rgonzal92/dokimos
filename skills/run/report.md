# Run Report

Read each applicable guide once per unchanged run. If unavailable, stop dependent work.

After the Info-only Check, plan the full scope and start the record before browser access.
Use one fresh RUN (1–64 ASCII letters, digits, dot, dash or underscore, starting with a letter or digit).
Use actual paths, one record or one group per shell call. Never chain writes. Only correct a confirmed pre-dispatch refusal. If a write may have run, check `report RUN` through the launcher and stop on doubt. Append redacted JSON with

`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" report RUN --record '<JSON>'`

Send decisions with their first batch, and every later batch, in the `plan` of
`browser_act` (step 3). Use this command for `start`, held decisions,
assessments, faults and reviews. Several reviews without a correction can go in
one JSON array. Dokimos checks every entry first and saves all or none.

Use JSON escape `\u0027` for apostrophes. Never include secrets, personal data,
field values or raw traffic. Keep each entry or group under 64 KiB and the run under 4 MiB. Stop immediately on
write failure. Never edit the record directly.

For protected cases, designated numeric record visits or independent checks on one row, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/protected.md` before start. Require live markers. Shortcuts also require a visible deployment revision.
For a Trusted Jira Criterion or General QA Requirement, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/authority.md` before start, decision or assessment. Never repeat the save.
For VERIFY FIX, multiple components, possible resume or a deployment change, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/deployment.md` before start or continuing. Pause on any change. Use the start’s configured revision when the deployment guide allows it. Otherwise require current linked proof.

1. Start once. Use command `test` for ticket verification, `run` for a supplied
   plan, or `bug-hunt` for exploration. Include every case, even blocked or
   unselected rows. Select every case for ticket verification. Keep all original
   criteria and Pages independent of plan edits. Use an empty ticket for ticketless work.
   Include all ticket claims and affected Pages at top level, even uncovered ones.
   Preserve declared pages and saved gaps. Include a new Page only for a requested
   check or a verified consumer of the behavior. Shared controls or keyword hits alone
   are leads. Keep disputed required paths blocking.
   Ask once per decision across case IDs. Avoid duplicate questions and gaps.
   Give the smallest permitted follow-up in actions for every distinct open decision.
   Use strings, e.g. `"exclusions":["/summary — outside the user’s explicit list-filter check"]`.
   For each `exclusions` entry name the candidate, cite the source and explain
   why it falls outside scope. Exclusions grant no coverage. The report lists
   selected case IDs per criterion and Page. Keep every unselected case intact.
   **Every open question, unclassified Gap or required Gap prevents an overall PASS.** Grade each case on its evidence.
   Advisory Gaps, `Note:` lines and `Notice:` lines stay visible without blocking.
   Put `Note:` and `Notice:` lines in notes, never in `gaps`. If one could affect a requested check,
   trace it and record what stays unproven as a separate Gap.
   Preserve all plan and packet gaps in `gaps`. At start mark informational items by
   their 1-based gap ID. Example for unknown automated coverage, unrelated map
   warnings and a shared header on another page, in that order:
   `"advisories":{"g1":"automation","g2":"mapping","g3":"lead"}`.
   Use only the applicable keys. Keep these visible in the final report.
   Never classify a missing rule, permission, prerequisite or required check as advisory.
   Mixed or uncertain relevance stays blocking. Advisory labels grant no coverage.
   Put verified facts, dates, setup and recovered lookup proof in the first decision note.
   Missing formal criteria alone add no gap if current rules cover everything and no required source or conflict remains. Retain failed replacements and every original warning.
   When all cases are held before any Attempt, keep every case in start.
   Summarize each ID, basis, prediction, checkpoint and blocker together
   in that one note. Skip separate decisions for unattempted cases.
   Still record every actual Attempt separately before acting.
   Use batch.revision_source user only for current explicit confirmation. Cite its basis in the decision
   note. Dokimos derives observed or history from matching release evidence and config from
   the saved Workspace revision. Use declared for a
   supplied, unverified revision and unknown for missing information. Never guess. Separate
   Dokimos build from application revision. Keep Deployment Evidence conflicts open.
   Without a configured version source or visible revision, use
   `"revision":"unknown","revision_source":"unknown"` for ordinary `Current`
   CHECK BEHAVIOR and REPRODUCE checks. Keep the Deployment Gap visible.
   For build-pinned checks or corrections, require a known revision. Put planned checks of sign-in,
   role, Agency and filters in Prerequisites. Cite verified sign-in in notes.
   Separate each observable fact from any required role, Agency or flag.
   Do not turn routine pre-run unknowns into an opening gap. Verify them
   before acting and block missing proof. Independently review requirements.
   Observations cannot set requirements. A rule silent about access does not
   by itself request a permission check. With sign-in verified, ask only about the missing required
   role or Agency at the end.
   Opening gaps g1, g2 and questions q1, q2 use their original 1-based positions.
   Bind each open, directly observable fact to its verifying case at start in
   `"observations":{"g1":"C1"}` or one required rule in `"requirements":{"q1":"C2"}`.
   Never bind a requirement or mixed item as an observation. Untyped entries
   need explicit user answers. Keep normal session observations in notes.
   Use only documented keys for `start` and its cases. Omit `note` and
   `plan`. Every entry in a case's `criteria` or `pages` list must match a
   string in the corresponding top-level list exactly. Use unique entries
   and exact case IDs in `selected`. Put the plan ID, build, approval and other context in the
   first decision's `note`. Set `"transition":true` on each case that compares
   before and after. Check the user's full rule before writing start.
   Include persistence across navigation (“same filters remain on return”)
   and a count that always uses the same snapshot (“unchanged across
   intervals”). Both require a fresh image in this case before the change.
   A label stating the rule cannot prove it holds across states.
   Use `false` for a single state only.
   Set `"visual":true` only on a case about layout, appearance or anything that
   UI Checks and the Snapshot cannot show, including General QA `Render`. That
   case needs its picture opened. Every other case is graded from text.
   If `start_check=on` and this run needs another role or Agency, name it once at
   the top level, such as `"start_check":{"role":"Dispatcher"}`. Never name an account.

   Before recording start, check what the rule requires. Verify sign-in, account, Agency,
   role, frame and readiness in every case. Never require the result as setup.

   - Report, filter or returned row alone → omit `protected`. For a count
     under a displayed threshold, verify the displayed condition in both images
     alongside the same row. Check it before each dependent action. Block if
     absent or changed. A displayed condition cannot prove a saved setting.
     For display-only requirements, record the untested storage boundary in
     the decision note. Never ask about extra work solely because it is possible.
   - A saved setting, prerequisite flag, hidden comparison, preparation,
     specific eligible record or role-dependent control needs independent proof.
     Set `"protected":true`, follow the protected guide and block without proof.
     Never downgrade a protected case.

   Before recording the scope, identify cases that depend on a shared
   change or more than one deployed component. For multiple components
   or a run that may resume, declare `dependencies` per the deployment guide.
   For a possible preparation or shared change, read and follow
   `${CLAUDE_PLUGIN_ROOT}/skills/run/preparation.md` first. Name the
   shared setting in each dependent case's `shared` array. Prefer
   existing suitable data. Never infer permission to change or restore it.

   Carry each Case Intent into `cases[].intent`. Include unresolved goals
   and rules by ID in `questions`. In the Test Plan example the user gave
   both for Submit, only a goal for Delete and neither for Cancel.

```json
{"kind":"start","command":"test","ticket":"ABC-1","criteria":["Submit visible"],"pages":["/items"],"cases":[{"id":"C1","intent":"CHECK BEHAVIOR","criteria":["Submit visible"],"pages":["/items"],"prerequisites":["Viewer"],"transition":false},{"id":"C2","intent":"REPRODUCE","criteria":[],"pages":["/items"],"prerequisites":["Viewer"]},{"id":"C3","intent":"UNCONFIRMED","criteria":[],"pages":["/items"],"prerequisites":["Viewer"]}],"selected":["C1","C2","C3"],"gaps":[],"exclusions":[],"questions":["Should Viewers see Delete in C2?","What is the goal for C3?","What should Cancel do in C3?"],"actions":[]}
```

2. Record each Attempt before acting. Increase attempt on a new Attempt.
   A held decision uses a number too.
   Include redacted reproduction steps, approvals, conditions, checkpoint and
   prior observations in note. Set authorized only for permitted actions and
   verified only after checking every prerequisite. Omit unknown fields.
   **Start Check.** With `start_check=on` in the Info-only Check, the first call on
   the blank page opens the application, verifies account, role and Agency on
   screen and records them. A match adds nothing to your work, so begin with
   the actual test and set `verified:true` once its other prerequisites hold.
   `start_check` in the reply names what differs. No test step ran and the
   plan was not saved. Stop on a wrong account. Correct a role or Agency only under
   the rules in **Browser safety and evidence**. If the user corrects it, send the
   call again and Dokimos compares again. To correct it yourself, close this run with
   `report RUN --finish`, choose the exact visible label with `browser_act` without
   `run_id` or `plan`, confirm it on screen and start a new run. A run that is
   stopped here may be finished for this. Until the check matches, only
   `Prerequisite` Attempts also run. A call that begins with `goto` compares on the
   start page. Never remove `[start_check]` to get past it.
   Activity on the start page is listed in the same field and stays open as
   `console in start-check.2` until reviewed.
   Verify flags, data and readiness yourself in both cases.

   Without a Start Check, verify identity and readiness first in a separate `Prerequisite` Attempt
   on the first selected case. Use `authorized:true` only
   for approved read-only access, `verified:false`, source for the setup
   requirement and expected for the role and Agency. Send its batch as in
   step 3 with revision `pending` if unknown. This Attempt never earns a verdict.
   Stop on identity mismatch. Only after visible verification start a new
   Attempt for the actual test, with fresh evidence.

```json
{"kind":"decision","case":"C1","attempt":1,"rule":"Prerequisite","note":"Open Items read-only to verify access","expected":"Viewer in Sample Agency","source":"Run prerequisites","authorized":true,"verified":false}
```

   For all three commands, check each shared rule against the current personally
   approved Requirement, Trusted Jira Criterion or direct user rule once for its dependent cases. Recheck
   on changes to source, approval, scope, role, data, settings or deployment.
   Record the review reference in source on each dependent decision. Use rule
   `Current` for equivalent meaning, `Gap` for revoked, conflicting or unclear
   authority, including edited user attribution. A saved plan cannot confirm itself.
   For changed meaning use `Stale Case`, preserve the original row and expected,
   and propose a replacement in note (limit 10 → 20 means test 21 instead of 11).
   Never send a batch for either blocked state. Continue independent checks
   and consolidate replacements and questions at the end.

   Record the goal's source in `note` and the applicable rule and its source
   in `expected` and `source`. Reserve Jira citations in `source` for a
   Trusted Jira Criterion. Put related ticket context for a user rule in
   `note`. A direct user rule must come from the current
   conversation and cover this case. Check `authorized` separately.
   Hold UNCONFIRMED Intent until the user confirms the goal. Then include
   `confirmed_intent` on each new decision for that case. Record the answer
   in `note` and resolve only answered questions in step 4.

   **Held cases.** Hold a case that needs approval as a whole, before its first
   step. Other cases share the page, so a half-filled form will be gone. If the
   need appears midway, stop before that action. Record a new decision with
   `authorized:false` and `resume`, the way back to the start of the case:

```json
{"kind":"decision","case":"C1","attempt":3,"rule":"Current","note":"Deleting needs approval","expected":"Order removed","source":"User this run","resume":{"path":"/orders","steps":[{"op":"click","target":"role:link:Open first"}]}}
```

   Give `path` as an address that opens directly. When it would contain a private
   record ID, use the list page with a step that opens the record by a safe label.
   Only without such a list use its pattern, such as `/orders/:id`, with
   `"needs_record":true`, and take the record from the plan or the user later.
   Name lasting targets in `steps`, never Refs. Leave typed values out and take
   them from the plan. Leave out any step that already saved or sent something.
   After approval the next Attempt must begin with `goto` to that same address,
   written from its first slash. Then
   repeat the setup steps on the live page.

   For a confirmed expectation use `Current` with its reviewed source.

```json
{"kind":"decision","case":"C1","attempt":2,"rule":"Current","note":"User requested a behavior check. Viewer verified in Sample Agency. Read-only access allowed.","expected":"Submit visible","source":"User this run, item form","authorized":true,"verified":true}
```

   For each verified `inferred` ID use `"rule":"Ticket + Code"`. Copy its
   exact citation to `source` and the linked ticket wording to `expected`.
   Assess it normally without a confirmation. A Jira refresh withdraws the
   inference. Recheck both sources in a new run before relying on it again.

   For a safe read-only suggestion use a separate decision. Supply the
   basis in `source` and proposed rule in `expected`. Set `conditions`,
   `checkpoint` and `decision.revision` as separate nonempty strings. The
   revision uses 1–64 ASCII letters, digits, dots, underscores or hyphens,
   starting with a letter or digit. Use `-` or `_` between parts of a manual
   label. Omit spaces and `|`. Each batch must use that exact revision.
   Hold its assessment until the end question. If the user confirms this
   exact rule in this run, reverify the context and include it in assessment,
   e.g. `"confirmation":{"expected":"No accessible Delete button","revision":"abc","checkpoint":"Item form","conditions":"Viewer"}`.
   Otherwise block or collect fresh safe proof in a new Attempt. Confirmation
   grants neither Intent nor permission for Live Effects.

```json
{"kind":"decision","case":"C2","attempt":1,"rule":"Suggestion","note":"User requested reproduction. Viewer verified. Read-only access allowed.","expected":"No accessible Delete button","source":"Similar form","authorized":true,"verified":true,"conditions":"Viewer","checkpoint":"Item form","revision":"abc"}
```

3. Check every proposed step before sending a batch. `Prerequisite`,
   `Suggestion` and `Ticket + Code` allow safe `goto`, `wait`, `check`,
   `scroll` and `field_state`. Never switch to `Current` to bypass these limits.

   Outside recovery and protected Attempts, `Suggestion` and `Ticket + Code`
   also permit one verified non-writing action in its own batch. Inspect the
   handler and indirect effects first. For a Live Effect or any doubt, stop
   that action and follow the approval guide. Never infer safety from a label.
   Bind the exact path, named role, operation and frontend line on the batch.
   Example for opening a tab on the configured application

   `"navigation":{"path":"/items","op":"click","target":"role:tab:History","code":{"file":"web:Panel.tsx","line":8,"text":"<button type='button' role='tab' onClick={() => setTab('History')}>History</button>"}}`

   Send the same target and operation alone, without scope, saved intent or
   burst. Use explicit non-submit tab buttons or dialog openers, `fill` on a
   searchbox, `select` on a native combobox in a search region, or targeted
   `press` of ArrowLeft, ArrowRight or Escape on a tab or searchbox. Keep
   controls outside forms. Only simple inline handlers setting local tab,
   filter, search, query, region, modal, dialog or details state qualify.
   Leave unsupported actions blocked. Continue independent reads.

   Prefer batched UI Checks for routine assertions, e.g.
   `{"op":"check","target":"testid:save","value":"disabled"}`. Use lowercase
   visible, hidden, disabled, enabled, checked, unchecked, pressed, expanded,
   readonly, editable, `count=<N>` or exact visible `text=<expected>` outside
   fields. Never use `text=` on a dropdown or other form field. Use simple
   CSS only. Avoid attribute selectors. For labels use a listed Ref or named role.
   Check table values on individual cells. A displayed count is cell text.
   Never concatenate cells for a whole-row `text=` check. Use `visible` on
   the row Ref for the image. Never count rows to check a cell value.
   The values valid, invalid and retained require
   the exact non-sensitive control filled in this run.

   **Plan and act in one call.** Give `browser_act` the RUN name as `run_id`, the
   newest `snapshot_id`, the `steps` and the batch as `plan`. For a new Attempt
   make `plan` an array of the decision and its first batch. Dokimos saves
   the plan before the first step and returns the new `batch` ID for the
   assessment. `browser_reset` and an Info-only Check with `profile=owned` on a
   blank page print the first `snapshot_id`.

   One `snapshot_id` backs one call that changes the page, including `goto`.
   Checks and waits leave it usable. Request a full Snapshot with `snapshot=true`. Set
   `snapshot=false` to keep the current Refs across a call of only checks or
   waits. After a changing call without one, take a `browser_snapshot`.
   `already ran` means that the earlier call was saved. Read `report RUN` and
   never send its steps again. A reply with `Nothing was sent or saved` leaves
   the plan, Attempt number and `snapshot_id` unused. Correct the call and send
   it again.

   For `batch.revision`, use the verified application revision with 1–64 ASCII
   letters, digits, dots, underscores or hyphens, starting with a letter or digit.
   Join parts of a manual label with `-` or `_`. Omit spaces and `|`. Give
   the stable redacted record alias in RUN's format. If the single-revision
   path applies, copy `configured_revision` unchanged into `batch.revision`.
   When a rule source is refused, record the decision alone with the report
   command to keep its Gap. Check every target and scope before sending.
   A read-only recovery Attempt stays read-only after success; start a separately
   authorized Attempt before any click, selection, fill or key. After `preflight`
   alone, Attempt 2 may adapt and act directly.
   Await each call before dependent ones. Keep RUN, case, Attempt and
   record fixed across related batches. One Attempt requires exactly one record alias, including panel and row checks. Never change alias to bypass uncertainty.
   The alias names the record across panels and rows. Separate setup navigation into a Prerequisite.
   Finish the active Attempt before the next decision. Capture the decisive
   checkpoint with screenshot=true on the final test batch.
   When a batch needs GraphQL evidence, include
   `"graphql_required":true` in that batch. Missing or incomplete
   checks block that Attempt even if later traffic succeeds. Verify the
   intended operation independently. A count alone cannot identify it.
   In that batch only a listed `background_operations` entry or a subscription
   stays out of the count. Other polls block it too.
   The subset `graphql_during_load` cannot prove the required operation.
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

   As `plan`, a later batch of the same Attempt and then a new Attempt look like
   these examples.

```json
{"kind":"batch","case":"C1","attempt":1,"revision":"abc","revision_source":"user","record":"item1"}
```

```json
[{"kind":"decision","case":"C1","attempt":2,"rule":"Current","note":"Viewer verified. Read-only access allowed.","expected":"Submit visible","source":"User this run, item form","authorized":true,"verified":true},{"kind":"batch","case":"C1","attempt":2,"revision":"abc","revision_source":"user","record":"item1"}]
```

   Open a verified route in one batch that waits for the expected Agency
   name. A request still running when a batch ends stays incomplete for good,
   and the wait gives slow ones time to finish. Put the address in `target`.
   In each example replace PLAN with a batch or pair like those above and
   SNAPSHOT_ID with the newest ID.

```json
{"run_id":"RUN","snapshot_id":"SNAPSHOT_ID","plan":"PLAN","steps":[{"op":"goto","target":"/items"},{"op":"wait","target":"text:Sample Agency"},{"op":"check","target":"text:Sample Agency","value":"visible"}]}
```

   If the Agency name may appear more than once on the main page, use a unique
   `role:` or `testid:` selector or a verified Intent Locator for both steps.
   If the wait times out, follow `wait_timeout` in the recovery guide. Use one
   exact Ref from the returned Snapshot. Send **goto alone** when another guide
   requires it or you have no verified Agency
   selector on the main page, such as when its name is inside a frame.
   Never append an unscoped heading wait.

```json
{"run_id":"RUN","snapshot_id":"SNAPSHOT_ID","plan":"PLAN","steps":[{"op":"goto","target":"/items"}]}
```

   Inspect the fresh Snapshot for the route, signed-in identity, Agency and
   visible frame containing the intended controls. If still loading, take
   a fresh Snapshot. Pass its `snapshot_id` with short Refs and frame tokens.

   Omit `steps[i].scope` for a Ref used as `target`, even in a frame.
   For a verified click, copy the listed Ref and ID from the same fresh
   Snapshot. Keep both `scope` and `find` out of the request.
   `{"run_id":"RUN","snapshot_id":"SNAPSHOT_ID","plan":"PLAN","steps":[{"op":"click","target":"REF"}]}`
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
   `{"run_id":"RUN","snapshot_id":"SNAPSHOT_ID","plan":"PLAN","steps":[{"op":"select","scope":"FRAME","target":"css:#time","value":"B"}]}`

   Dokimos checks each target when its step comes. A `role:` target may name a
   control that an earlier click in the call reveals, such as an item of an
   opened menu. A Ref goes stale when its control, its row or the Page address
   changes. `"halted":"unsent"` means that `steps_completed` steps ran and the
   next was never sent. Continue in the same Attempt from the returned Snapshot
   and leave the completed steps out.

   After an action changes the view, confirm its effect in the returned Snapshot
   before using a dependent Ref. Keep uncertain waits and checks out of the
   action batch. When a list and its details panel
   repeat text, avoid `text:`. Check each unique cell such as `role:cell:Open`
   in a new read-only batch for the same case and Attempt. Never replay the action.
   A row button can cover individual cells. **End the screenshot batch on
   the whole row** using its fresh Ref. With multiple tables in one frame,
   use the fresh row Ref from the intended table for the final visible check.
   A frame scope cannot select a table. Never add a speculative row selector
   after the required checks. Verify required row totals in the complete
   Snapshot under the intended table heading. Only when the rule requires
   exactly one result and the table has a verified unique ID, use e.g.
   `{"op":"check","target":"css:#results tbody tr","value":"count=1"}`
   with that ID in its verified frame. Confirm each value is legible in
   the image. Keep obscured or unreadable claims BLOCKED.
   Resolve activity only with evidence explaining that event, such as an
   independent source matched to the observed state.

   In another call, wait for the unique ready marker there and
   check the intended control. Replace FRAME, SNAPSHOT_ID and the example
   selectors with the verified live values. Never change the assertion to pass.

```json
{"run_id":"RUN","snapshot_id":"SNAPSHOT_ID","plan":"PLAN","steps":[{"op":"wait","scope":"FRAME","target":"role:textbox:Amount"},{"op":"check","scope":"FRAME","target":"role:button:Submit","value":"visible"}],"screenshot":true}
```

   Before a negative check, verify readiness and the exact scope. Use
   `hidden` for hidden or absent and `count=0` for zero matches. A Ref can
   check absence only in the Snapshot that listed it. After a new Snapshot
   drops the control, use a stable `role:`, `testid:`, `text:`, or simple
   `css:` selector in the verified scope. Use
   `unchecked` only for checkable controls. `pressed` and `expanded` have
   no negative forms. If the exact claim lacks safe proof, leave it BLOCKED.
   For example, check C2 separately for no accessible Delete button in
   the ready form. Hold its verdict and continue independent cases.

```json
{"run_id":"RUN","snapshot_id":"SNAPSHOT_ID","plan":"PLAN","steps":[{"op":"wait","scope":"FRAME","target":"role:textbox:Amount"},{"op":"check","scope":"FRAME","target":"role:button:Delete","value":"count=0"}],"screenshot":true}
```

   For safe visual proof end the batch with a unique `wait` or UI Check and
   `screenshot=true`. Dokimos can center that target within the scroll limit
   and checks its visibility through the frames around capture.
   Reuse automatic failure captures. Keep original images private. Never request a
   picture with a Field State Check or replay a trigger for evidence.

   In a stable view batch one case's compatible UI Checks together (up to
   20 steps). For comparisons verify every claimed value through the last
   required row of each table with UI Checks or the Snapshot. Check visible columns
   without switching views unless the rule tests switching. If incomplete,
   end a separate read-only batch on each missing table, region or row with
   `screenshot=true`. Keep case, Attempt and record. Scroll safely.

   For a transition, capture both states in the same case and Attempt.
   Follow prescribed order. Otherwise start at the named default and end
   at the requested comparison state. Never borrow another case's proof.
   Before any trigger, use only `check` or `wait` in the first batch with
   `screenshot=true`. Start from the current state without reloading.
   Finish any necessary authorized setup in an earlier Attempt. Even a
   selection before the first image invalidates transition proof.
   Recheck the start even if another case established it. Then make the planned change,
   e.g. choose a different interval or navigate away and back. Check and
   capture the final state.
   Check both states with a UI Check in the first and the final batch. The report
   includes a changed pixel count, bounding box and highlighted diff. Verify the
   intended change yourself. Open both images only for a `visual` case.
   An unchanged image cannot support PASS. A dimension mismatch or missing
   comparison leaves a Gap. If either original is missing, mark the case BLOCKED.
   Never replay the trigger to replace evidence.

   When the rule includes keeping a filter or typed value, verify the
   original non-sensitive field after returning. Use a UI Check such as
   `{"op":"check","target":"role:searchbox:Search","value":"retained"}`
   with the live selector, frame and Snapshot ID. This compares privately
   with the value filled earlier in this run. Never read it back or refill.
   Matching rows cannot prove retention. If the check is unavailable,
   keep the field claim BLOCKED and preserve independent list evidence.

   For an intermittent symptom or planned repetitions of one check,
   read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/intermittent.md` before testing. Repeating a
   check against one unchanged sample cannot verify an intermittent fix.

4. Assess the actual test after its last observation, holding suggestions
   until confirmation. Use the exact last batch ID in `batch`.
   Use only this case's images from one Attempt, record alias, Dokimos build
   and application revision. Judge the claimed state from the UI Checks,
   the returned Snapshot and the request counts. End the decisive batch with a UI
   Check of the claim and `screenshot=true`. The image stays on disk for the user.
   Open it only for a `visual` case or when text cannot settle the claim, because
   its content then joins this conversation. Set `"viewed":true` in the
   assessment only after opening every image it relies on. Without it, Dokimos
   gives PASS or FAIL only when the final batch, and for a transition also the
   first, ends with a UI Check, with nothing but waits after it. A `visual` case and
   an intermittent series with `visual` always need `viewed`, and stay BLOCKED
   when the checked control is covered in an image they rely on.
   Never report a value that no check or Snapshot showed.
   Set `"decisive":false` for cropped or missing proof, a missing interval,
   a partial action or an uncertain state.
   Use match, contradiction or uncertain. A failed UI Check alone cannot
   establish contradiction. Include explanation only when evidence accounts
   for every unexpected count. Never replay for missing proof.

```json
{"kind":"assessment","case":"C1","attempt":2,"batch":"BATCH_ID","actual":"Submit visible","conclusion":"match","decisive":true}
```

   An assessment accepts only `kind`, `case`, `attempt`, `batch`, `actual`,
   `conclusion`, `decisive`, `explanation`, `confirmation`, `finding`,
   `viewed`, `match_basis`, `relevance`, `incidentals`, `exclusion`, `cause`,
   `independent_evidence` and `general`.

   For any possible defect, incidental symptom or recheck,
   read and follow `${CLAUDE_PLUGIN_ROOT}/skills/test/recording.md` before assessment. Unknown relevance blocks PASS.

   On a printed `reset_id`, an unexplained activity count, a user acknowledgment or a wrong resolution,
   read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/reviews.md` before the next Attempt, any review of it or the end question.
   Review every Attempt, including Prerequisites. A clean later batch cannot
   explain earlier activity. Never infer consent.

5. Revisit every opening gap and question. Preserve unresolved scope,
   coverage and conflicting evidence. An observed role cannot supply a
   required role or permission. A displayed setting cannot establish its source.
   Resolve one exact opening item per review. Record independent answers
   together as one group. Example for a current user answer
   `{"kind":"review","item":"q1","source":"user","reference":"Use Dispatcher","resolved":["Which role?"],"evidence":"User confirmed the required role"}`.
   Verify the quote in this conversation. The journal cannot authenticate it.
   For `rule` use the bound case's current approved source and exact expected
   result as reference and evidence. For `observation` use the bound passing
   assessment's batch ID and exact actual result. Verify the exact fact before resolving.
   For example, after the bound case proves the displayed setting in its own images:
   `{"kind":"review","item":"g1","source":"observation","reference":"BATCH_ID","resolved":["Displayed interval unknown"],"evidence":"Interval shows five minutes"}`.
   Copy the actual text and batch ID from that assessment. Never grant approval this way.
   Correct a mistake through the reviews guide. Keep the original.
   Reassess dependent work before proceeding. Never replay an action.

   Required requests, preparation, interrupted actions and current evidence still need verification.
   Keep Observations visible. They do not block independent results. Explain errors
   in the tested batch through a review citing independent evidence. A user's
   acknowledgment alone cannot explain a required failure. Never relay diagnostic text.
   Use `report RUN` for an explicit preview when a review needs it or for recovery.
   Never finish to bypass a refusal or during recovery. After all reviews and
   required browser cleanup, use the same launcher with `report RUN --finish`
   directly. This closes the run, grades the evidence and publishes the full
   Markdown report. Report its totals and verdicts unchanged. Only test grades
   a ticket. State observed limits for hunts. Read legacy Markdown directly
   without regrading. When only the outcome and file location are needed,
   `report RUN --finish --summary-only` returns JSON with the command, verdict,
   display label, report path and publication status. Use the label for scope.
   If publication failed and the run is already closed, correct the storage
   problem and regenerate with `report RUN` alone. Never repeat browser steps
   or update Findings to regenerate a report.

On a read-only interruption, refused batch, ambiguous check, timeout or cropped proof, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/recovery.md` before attempting recovery. Preserve the original failure. Never retry an uncertain effect.

## Execution faults

Stop the whole run immediately on `safety`, after three consecutive distinct cases blocked by the same confirmed `environment` problem, or after a trailing streak of `unknown` faults spanning three distinct Pages (or three cases without Pages). For confirmed `automation` problems, stop further cases on the affected Page after three consecutive distinct cases with the same cause and continue unrelated Pages. Count repeated Attempts once. PASS or confirmed FAIL resets the count on the affected scope. Continue safe independent checks across a shared defect.

Record every execution problem before assessment and before the next Attempt as in Recording a fault in `${CLAUDE_PLUGIN_ROOT}/skills/run/recovery.md`. Never replay uncertain actions.

## Browser safety and evidence

Continue step 3 of the run or hunt after setting scope and checking approvals.
Follow steps 4 and 5 below for browser work. The numbered steps above describe recording.

   Stop immediately for sign-in, account, Agency, browser start, project or ownership, build or version mismatch or report-saving problems. Apply Execution faults in `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md` before continuing. Never probe ownership with status. Repeat the Info-only Check on reconnect before page work. It reports configured mode and page state: `none`, `blank`, `open` or `unknown` (shared).
   On first use, `/clear`, conversation switch, reconnect or uncertain continuity discard old refs, screenshots, approvals and cached results before choosing a path. Stop if strict isolation is required. Block interrupted work and never replay.
   On a sign-in expiry or login prompt at any time, a reconnect, a Shared Browser (`unknown`), an earlier run or `/compact` in this conversation, settings that may have changed while connected, an unclear mode, an uncertain update or a tool schema error, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/session.md` before page access or reset.
   Never run setup or check status solely for a new task, restart or `/clear`.
   **Default on first use or broken continuity only.** An empty chat proves nothing. Read page state from this conversation's Info-only Check. On `open` never inspect the prior page. With `headless=false` warn that closing all managed tabs can lose drafts and session-only sign-in. Ask once for permission. Stop on refusal. On `blank` with `profile=owned` continue without reset or live check. This connection holds the Saved Profile lock. On `none`, temporary `blank`, `open` with `headless=true` or approval use `browser_reset` with `reload_auth=true` once before any ordinary snapshot, action or navigation. Never ask for `none`, `blank` or `open` with `headless=true`. `unknown` means shared: take the shared path. Expect one blank tab. Site data can persist.
   **All paths.** After reset compare the build with the Info-only Check. Stop on start or reset failure, build mismatch, BUSY, LOCK_PRESENT or restored tabs. Never remove locks, force closure or retry without a state change. For MISSING or EXPIRED use /dokimos:login. For BUSY, LOCK_PRESENT or restored tabs use /dokimos:setup. Record counts from before the run once outside cases. Never use them for verdicts or replay. With none or only `unassigned_graphql` proceed unless blocked. For popups including `unassigned_popup_blob_seen`, downloads, other counts or incomplete results at the start of a conversation pause and ask before page access. After the run's own popup reset note the popup beside the blocked case and continue.
   After reset, login, expiry, switch or fresh start verify visible sign-in and active selection on the approved site before protected work. Stop on wrong account. On a login prompt follow expiry guidance. With a Standing Approval and another Agency selected, choose the named Agency by its exact unique visible name, re-read the screen and confirm it. Stop if it is missing, duplicated or uncertain. Without one, stop for personal correction or ask the user to authorize one exact unique visible choice. Re-read independently. Never replay or count-match selection. Cached controls prove no identity. Keep IDs local.
   Never edit counted.allow. Click a numbered button such as "3 Pending" once from a fresh Snapshot ref without save_as. Saved numbered buttons need personal approval via /dokimos:setup. A denial blocks the case. Never bypass it. Never enroll records, inputs or Agency choices.
4. Keep one agent and tab. Await one browser call at a time, including reset and snapshot. In a partial batch (`steps_completed` below the steps sent), only `check_failed=true` signals a UI Check assertion failure. Record it and continue remaining read-only Test Cases on the same record only if all actions completed with confirmed effects. After `halted`, continue as in recording step 3. For a batch recorded as `preflight`, wait timeout or cropped checkpoint, follow Read-only recovery in `${CLAUDE_PLUGIN_ROOT}/skills/run/recovery.md`. `preflight` means that nothing ran, for writes too. Any other partial batch or failed, incomplete or unconfirmed action (including a skipped action) blocks every case on the same record. Never replay a completed click. Continue with other records. Unless stopped for /dokimos:setup or /dokimos:login, end in default mode with `browser_reset` with `reload_auth=true` as the last browser call, without asking.
   Use 1–20 ordered `browser_act` steps. Use visible navigation or unscoped `{"op":"goto","target":"/sample"}` with a verified path. Never guess routes. Verify Prerequisites in a separate first Attempt. For each batch, follow step 3 in `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md` for allowed steps, UI Check values, Refs, frame scope, `save_as` and checkpoints.
   Recheck Agency and readiness after navigation. Ignore transient states. Before judging access, `wait` for the expected Agency name, then `check` it in the same batch. A label such as "No Access" can show briefly while the page loads. After view changes wait for readiness before a fresh snapshot. Never read back form values.
   `browser_act` normally returns a fresh Snapshot. For `Partial changes`, use only listed Refs and follow the form and Cursor rules in `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md`. **Never add top-level `find` or `scope` to `browser_act`.** Both action and standalone Snapshots default to 120 lines. If the control is past the printed lines, continue that Snapshot with `browser_snapshot(cursor=..., max_lines=200)`. Pass the newest Cursor without `find` or `scope` until you find the control, finish the scan or reach a limit. A new Snapshot replaces the Cursor and its Refs. Use a separate `browser_snapshot` to scope to a known subtree or use find for a literal role or label. After filtering, take an unfiltered `browser_snapshot` before acting. Discard earlier scopes. Check the whole page for outer panels.
   A filtered miss never proves absence. Before declaring a control missing, scan unfiltered to the last cursor, including fixed footers, frames and outer portals. Report labels, scopes, pages and limits. Block incomplete searches. After a view change inspect a fresh unfiltered tree before filtering. Unlisted tokens were never delivered in this view. Stale refs have lost their snapshot or identity.
   Use hover to reveal a tooltip, then read it while visible. A vanished toast means gone now, never proof it was never shown. Check the active frame and mounted row again after scrolling. Re-read selected, checked and expanded states after changes. Busy grids and skeletons require an independent ready marker. A restriction panel blocks the underlying case. Label canvas-only content not observable unless original visual evidence proves the required detail.
   Before the first fill, select, key press or script on an element, and before opening a menu, picker or dialog, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/entries.md` before that step. Leaving a field can save it, which is a Live Effect.
   If a required action stays disabled or confirmation fails, use a fresh read-only checkpoint with screenshot=true, inspect nearby visible validation and the image. Never infer empty fields or cause from disabled state alone.
   A snapshot's first line gives its snapshot_id, such as `snapshot=s12`. Rows list short refs like `e24` and frame tokens like `f1`. Pass that snapshot_id once per browser_act or browser_snapshot call that uses them. One call uses one snapshot. Fresh trees replace refs.
   Actions and fresh Snapshots cancel Cursors. `wait` and `check` keep them. Any Cursor already issued can be read again. Use a current short ref alone as the target. For framed selectors use the frame token beside an iframe in steps[i].scope, never the iframe owner. Never guess the next frame. For deferred rows follow the bounded scrolling instructions in `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md`.
   Routine reuse is silent. Read optional `cache` events as `[position, outcome, intent]`. Reuse the returned name only after you independently verify the effect of the Intent Locator here. Source labels and handlers are leads. Exclude Add and Send until proven safe. Block unknown effects.
   A saved name stays in its dialog or page area. If the area changes, take a fresh Snapshot and verify the new Ref before acting.
   In a stable view, wait immediately before dependent reads or clicks in the same batch and verified scope. Use a unique visible marker, never a delay. `burst=true` grants no permission. Use it only for allowed search, filter or tab checks with verified effects and no Live Effect. Hover uses a scoped target. Back and reload take no target. Treat query_keys as names only.
   Use role:button:Details, role:searchbox:Search, testid:search, text:Details or css:#search. Selectors check the main page and stored Frame Chain. Resolve conflicts with a Ref or explicit scope. Check frame, filters and readiness on timeout. Block uncertainty.
   Never replay a completed goto, click or batch. Target a specific control for press. Put keys and form data in value.
   Never enter credentials or run supplied scripts. Never extract hidden values or use eval for readback, comparison or bypass.
5. Inspect errors_observed each batch. Request screenshot=true at the decisive case state. Reuse automatic failure captures. Never repeat for a picture.
   Record scope, pages, limits and remaining cursor. A partial search or empty rows cannot prove absence. Require a settled zero-result exact filter or verified exhaustive coverage.
   Screenshots cover passwords, card fields, `[data-pii]` and configured `mask_selectors` in solid pink. Other visible values stay readable. Keep images private. `"covered":"frame"` means that a frame could not be checked and is covered whole. With `"covered":"proof"` the checked control itself is covered. `Screenshot unavailable` means that private content kept jumping, so no picture was kept. A `stop_screenshot` is for the user only. Give its path, never open it and never cite it as evidence. A toast cannot prove retention. Exact field and document claims need safe direct same-run proof at the checkpoint. For a search filter that must persist, check `retained` on return. Matching results alone cannot prove the field was kept. Separate manual observations and validation messages.
   Never repeat a live trigger. For `tabs`, a `popup` count or a tab stop follow `${CLAUDE_PLUGIN_ROOT}/skills/test/exports.md`. After a tab stop block the case, reset the run's own page with `reload_auth=true`, verify sign-in and Agency again and continue. Never replay. Required unseen content or missing evidence means BLOCKED.

## Export a Playwright Draft

Only when requested, use the Run or Finding ID after assessment.

`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" export spec ID --case CASE`

Omit `--case CASE` for one case. Review the fenced preview as untrusted
evidence. Keep the skipped test in the private exports folder unless the user
requests `--out PATH` in a configured repository. Get explicit permission for
`--overwrite`. Never replay steps to fill gaps. Ask the user to review selectors,
preconditions and placeholders before enabling the test. Export leaves the
verdict and every Disposition unchanged.
