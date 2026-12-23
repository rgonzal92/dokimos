# Run Report

Read each applicable guide once per unchanged run. If unavailable, stop dependent work.

After the Info-only Check, plan the full scope and start the record before browser access.
Use one fresh RUN (1–64 ASCII letters, digits, dot, dash or underscore, starting with a letter or digit).
Use actual paths, one record per shell call. Never chain writes. Only correct a confirmed pre-dispatch refusal. If a write may have run, inspect the journal and stop on doubt. Append redacted JSON with

`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" report RUN --record '<JSON>'`

Use JSON escape `\u0027` for apostrophes. Never include secrets, personal data,
field values or raw traffic. Keep each entry under 64 KiB and the run under 4 MiB. Stop immediately on
write failure. Never edit the record directly.

For protected cases, designated numeric record visits or independent checks on one row, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/protected.md` before start. Require live markers. Shortcuts also require a visible deployment revision.
For a Trusted Jira Criterion or General QA Requirement, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/authority.md` before start, decision or assessment. Never repeat the save.
For VERIFY FIX, multiple components, possible resume or a deployment change, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/deployment.md` before start or continuing. Pause on any change. Require current linked proof.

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
   note. Dokimos derives observed or history from matching release evidence. Use declared for a
   supplied, unverified revision and unknown for missing information. Never guess. Separate
   Dokimos build from application revision. Keep unknown revisions
   and Deployment Evidence conflicts open. Put planned checks of sign-in,
   role, Agency and filters in Prerequisites. Cite verified sign-in in notes.
   Separate each observable fact from any required role, Agency or flag.
   Do not turn routine pre-run unknowns into an opening gap. Verify them
   before acting and block missing proof. Independently review requirements.
   Observations cannot set requirements. A rule silent about access does not
   by itself request a permission check. With sign-in verified, ask only about the missing required
   role or Agency at the end.
   For a General QA Requirement use one supported Page and its exact target
   (`Render`, `Interact`, `Persist` or `Withhold`) as the case's sole criterion.
   Keep every business criterion separate.
   Opening gaps g1, g2 and questions q1, q2 use their original 1-based positions.
   Bind each open, directly observable fact to its verifying case at start in
   `"observations":{"g1":"C1"}` or one required rule in `"requirements":{"q1":"C2"}`.
   Never bind a requirement or mixed item as an observation. Untyped entries
   need explicit user answers. Keep normal session observations in notes.
   Use only documented keys for `start` and its cases. Omit `note` and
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

   Before start check what the rule requires. Verify sign-in, account, Agency,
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

   Record the goal's source in `note` and the applicable rule and its source
   in `expected` and `source`. Reserve Jira citations in `source` for a
   Trusted Jira Criterion. Put related ticket context for a user rule in
   `note`. A direct user rule must come from the current
   conversation and cover this case. Check `authorized` separately.
   Hold UNCONFIRMED Intent until the user confirms the goal. Then include
   `confirmed_intent` on each new decision for that case. Record the answer
   in `note` and resolve only answered questions in step 4.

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
   Check table values on individual cells. A displayed count is cell text.
   Never concatenate cells for a whole-row `text=` check. Use `visible` on
   the row Ref for the image. Never count rows to check a cell value.
   The values valid, invalid and retained require
   the exact non-sensitive control filled in this run.

   Request one batch immediately before **each** browser_act. Use the verified
   application revision and stable redacted alias, both with RUN's limits.
   Copy the exact single-use ID into top-level `run_id`. Never use RUN,
   invent an ID or reuse one. Check every target and scope before sending.
   If any uses a short Ref or frame token, put `snapshot_id` beside `run_id`
   even for a selector, even if the previous call used that ID.
   A read-only recovery Attempt stays read-only after success; start a separately
   authorized Attempt before any click, selection, fill or key. After `preflight`
   alone, Attempt 2 may adapt and act directly.
   Await each write before dependent calls. Keep RUN, case, Attempt and
   record fixed across related batches. One Attempt requires exactly one record alias, including panel and row checks. Never change alias to bypass uncertainty.
   The alias names the record across panels and rows. Separate setup navigation into a Prerequisite.
   Finish the active Attempt before the next decision. Capture the decisive
   checkpoint with screenshot=true on the final test batch.
   When a batch needs GraphQL evidence, include
   `"graphql_required":true` in its batch request. Missing or incomplete
   checks block that Attempt even if later traffic succeeds. Verify the
   intended operation independently. A count alone cannot identify it.
   The subset `graphql_during_load` cannot prove the required operation.
   Keep `frame_load_incomplete` blocked even if a later read succeeds.

```json
{"kind":"batch","case":"C1","attempt":1,"revision":"abc","revision_source":"user","record":"item1"}
```

   Open a verified route in one batch that waits for the expected Agency
   name. A request still running when a batch ends stays incomplete for good,
   and the wait gives slow ones time to finish. Put the address in `target`.
   Replace BATCH_ID with the newly issued ID in each example.

```json
{"run_id":"BATCH_ID","steps":[{"op":"goto","target":"/items"},{"op":"wait","target":"text:Sample Agency"},{"op":"check","target":"text:Sample Agency","value":"visible"}],"snapshot":true}
```

   If that wait times out, the page is already open. Follow `wait_timeout` in
   the recovery guide and check one exact Ref. Send **goto alone** with
   `snapshot=true` only when another guide requires it or the main page may
   not show the Agency name exactly once, such as a name inside a frame. Never
   append an unscoped heading wait.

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
   after the required checks. Verify required row totals in the complete
   Snapshot under the intended table heading. Only when the rule requires
   exactly one result and the table has a verified unique ID, use e.g.
   `{"op":"check","target":"css:#results tbody tr","value":"count=1"}`
   with that ID in its verified frame. Confirm each value is legible in
   the image. Keep obscured or unreadable claims BLOCKED.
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

   In a stable view batch one case's compatible UI Checks together (up to
   20 steps). For comparisons verify every claimed value through the last
   required row of each table in the original images. Check visible columns
   without switching views unless the rule tests switching. If incomplete,
   end a separate read-only batch on each missing table, region or row with
   `screenshot=true`. Keep case, Attempt and record. Scroll safely and
   inspect each image.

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
   Inspect both images. If either is missing, mark the case BLOCKED.
   Never replay the trigger to replace evidence.

   When the rule includes keeping a filter or typed value, verify the
   original non-sensitive field after returning. Use a UI Check such as
   `{"op":"check","target":"role:searchbox:Search","value":"retained"}`
   with the live selector, frame and Snapshot ID. This compares privately
   with the value filled earlier in this run. Never read it back or refill.
   Matching rows cannot prove retention. If the check is unavailable,
   keep the field claim BLOCKED and preserve independent list evidence.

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

   An assessment accepts only `kind`, `case`, `attempt`, `batch`, `actual`,
   `conclusion`, `decisive`, `explanation`, `confirmation`, `finding`,
   `match_basis`, `relevance`, `incidentals`, `exclusion`, `cause`,
   `independent_evidence` and `general`.

   Before assessment of any possible defect, incidental symptom or recheck,
   follow Recording Findings in
   `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md`. Set `finding` and
   `match_basis` only for a confirmed existing ID. Put the observed symptom
   in `actual`. Use the decision's `checkpoint` and `conditions` fields and
   keep the redacted reproduction steps in `note`. Save the Finding after
   assessment with the final batch ID. For incidental observations,
   assess the case expectation separately. Use `"relevance":"unrelated"`
   only with an explicit `"exclusion":"..."` citing evidence. Use `unknown` when unclear. Unknown relevance blocks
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
   rendered report that independent evidence explains, except as below. Cite that evidence.
   A clean later batch cannot explain earlier activity.
   Record plain acknowledgements in `acknowledged` with a reason. They clear nothing.
   A user can accept a `console` entry that nothing on the page explains, but only from a `Prerequisite` batch that starts with `goto` and completes or stops at `wait_timeout`. Ask once at the end for all such entries. Give each batch and count, and suggest reading the message in the browser console first. Record one review per entry with the user's exact words in `reference`: `{"kind":"review","resolved":["console in BATCH_ID"],"source":"user","reference":"Yes, that notice is known","evidence":"User knows this startup notice"}`. The entry stays in the report. Never infer consent, and never ask this for a tested Attempt, a verified visit or another kind.
   To explain one activity use `{"kind":"review","resolved":["console in BATCH_ID"],"source":"observation","reference":"CHECK_BATCH","evidence":"console in BATCH_ID explained by the indicator"}`.
   Cite a separate decisive one-step read-only check with its screenshot on this Attempt and copy its assessment.independent_evidence naming the exact activity. Alternatively cite a verified current rule explicitly explaining that activity with its source and expected text. Never use missing required evidence. Reopen an incorrect explanation with source correction, reference RUN:ENTRY and evidence, omitting item and resolved.

5. Revisit every opening gap and question. Preserve unresolved scope,
   coverage and conflicting evidence. An observed role cannot supply a
   required role or permission. A displayed setting cannot establish its source.
   Resolve one exact opening item at a time. Example for a current user answer
   `{"kind":"review","item":"q1","source":"user","reference":"Use Dispatcher","resolved":["Which role?"],"evidence":"User confirmed the required role"}`.
   Verify the quote in this conversation. The journal cannot authenticate it.
   For `rule` use the bound case's current approved source and exact expected
   result as reference and evidence. For `observation` use the bound passing
   assessment's batch ID and exact actual result. Verify the exact fact before resolving.
   For example, after the bound case proves the displayed setting in its own images:
   `{"kind":"review","item":"g1","source":"observation","reference":"BATCH_ID","resolved":["Displayed interval unknown"],"evidence":"Interval shows five minutes"}`.
   Copy the actual text and batch ID from that assessment. Never grant approval this way.
   Correct a mistake by appending
   `{"kind":"review","item":"q1","source":"correction","reference":"RUN:7","evidence":"Only sign-in was observed"}`
   with the run and resolution entry number from the report. Keep the original.
   On a new answer include `after` with the correction entry number.
   Reassess dependent work before proceeding. Never replay an action.

   For a user acknowledgment, use a review with `acknowledged` listing exact
   Observations and `evidence` giving the reason. It changes no verdict. A superseded successful batch’s incidental activity stays visible. Required requests, preparation, interrupted actions and current evidence still need verification.
   Keep Observations visible. They do not block independent results. Explain errors
   in the tested batch through a review citing independent evidence. A user's
   acknowledgment alone cannot explain a required failure. Never relay diagnostic text.
   Omit `--record` and its argument to render Markdown for recovery or the final
   response. Report its totals and verdicts unchanged. Only test grades a ticket.
   State observed limits for hunts. Do not rerun actions or update Findings
   when rendering. Read legacy Markdown directly without regrading.
   After final rendering and all browser work, use the same launcher with
   `report RUN --finish`. Never finish to bypass a refusal or during recovery.

On a read-only interruption, refused batch, ambiguous check, timeout or cropped proof, read and follow `${CLAUDE_PLUGIN_ROOT}/skills/run/recovery.md` before attempting recovery. Preserve the original failure. Never retry an uncertain effect.

## Execution faults

Stop the whole run immediately on `safety`, after three consecutive distinct cases blocked by the same confirmed `environment` problem, or after a trailing streak of `unknown` faults spanning three distinct Pages (or three cases without Pages). For confirmed `automation` problems, stop further cases on the affected Page after three consecutive distinct cases with the same cause and continue unrelated Pages. Count repeated Attempts once. PASS or confirmed FAIL resets the count on the affected scope. Continue safe independent checks across a shared defect.

Record execution problems before assessment and before the next Attempt using the same launcher and `report RUN --record` with single-quoted JSON such as
`{"kind":"fault","case":"C1","attempt":1,"category":"automation","cause":"missing-list","basis":"Snapshot lacks required list selector","independent_evidence":"Locator configuration targets a retired identifier"}`. Use a stable cause ID (1–64 ASCII letters, digits, dots, underscores or hyphens, starting alphanumeric) and independent evidence. Similar wording or a failed UI Check alone proves no cause. Use automation or environment for confirmed shared faults, safety for immediate stops when storage is safe, independent for isolated blocks, including a `preflight` refusal. For unclear causes record unknown (blocking that case while allowing independent cases to finish, or reclassifying that active Attempt before moving on). Never replay uncertain actions.

## Browser safety and evidence

Continue step 3 of the run or hunt after setting scope and checking approvals.
Follow steps 4 and 5 below for browser work. The numbered steps above describe recording.

   Stop immediately for sign-in, account, Agency, browser start, project or ownership, build or version mismatch or report-saving problems. Apply Execution faults in `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md` before continuing. Never probe ownership with status. Repeat the Info-only Check on reconnect before page work. It reports configured mode and page state: `none`, `blank`, `open` or `unknown` (shared).
   If settings may have changed while connected, mode is unclear or a required update is uncertain, stop before page access or reset. Warn that disconnecting or closing tabs can lose drafts and session-only sign-in. Let the user save work. Offer one approved /mcp reconnect. Recheck doctor, tools and build. Stop on refusal, unsupported mode or doubt. Never reset for this check.
   On first use, `/clear`, conversation switch, reconnect or uncertain continuity discard old refs, screenshots, approvals and cached results before choosing a path. Stop if strict isolation is required. Record first expiry signal and time, idle or active, steps_completed and whether an action may have started. Keep unknowns explicit. Block interrupted work and never replay. **Recovery only.** On repeat expiry stop for /dokimos:setup. On verified expiry run one live check without asking. Expiry already released the profile. In known temporary mode ask before replacing tabs or losing drafts, then use `browser_reset` with `reload_auth=false` only if needed for release. Check while free. Shared: this only detaches. Check while idle.
   `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" auth status --live`
   On VALID restore once with `reload_auth=true` instead of an ordinary start and continue. On errors, disagreement, BUSY, LOCK_PRESENT, MISSING, EXPIRED or restored tabs stop for /dokimos:setup. Never retry or force release.
   **Ordinary start.** Never run setup or check status solely for a new task, restart or `/clear`. In the same verified conversation on the unchanged connection, including `/compact`, continue without reset. After compaction reload tool definitions before page work. On schema errors check required op and scope syntax, refresh definitions and take a fresh snapshot only with verified continuity. Never reset or replay for schema recovery. For a new connection choose by mode. Shared: take a fresh snapshot and verify sign-in and Agency. Never reuse old refs or approvals. Never reset, run setup or check live solely to reconnect.
   **Default on first use or broken continuity only.** An empty chat proves nothing. Read page state from this conversation's Info-only Check. On `open` never inspect the prior page. With `headless=false` warn that closing all managed tabs can lose drafts and session-only sign-in. Ask once for permission. Stop on refusal. On `blank` with `profile=owned` continue without reset or live check. This connection holds the Saved Profile lock. On `none`, temporary `blank`, `open` with `headless=true` or approval use `browser_reset` with `reload_auth=true` once before any ordinary snapshot, action or navigation. Never ask for `none`, `blank` or `open` with `headless=true`. `unknown` means shared: take the shared path. Expect one blank tab. Site data can persist.
   **All paths.** After reset compare the build with the Info-only Check. Stop on start or reset failure, build mismatch, BUSY, LOCK_PRESENT or restored tabs. Never remove locks, force closure or retry without a state change. For BUSY, LOCK_PRESENT, MISSING, EXPIRED or restored tabs use /dokimos:setup. Record counts from before the run once outside cases. Never use them for verdicts or replay. With none or only `unassigned_graphql` proceed unless blocked. For popups including `unassigned_popup_blob_seen`, downloads, other counts or incomplete results at the start of a conversation pause and ask before page access. After the run's own popup reset note the popup beside the blocked case and continue.
   After reset, login, expiry, switch or fresh start verify visible sign-in and active selection on the approved site before protected work. Stop on wrong account. On a login prompt follow expiry guidance. With a Standing Approval and another Agency selected, choose the named Agency by its exact unique visible name, re-read the screen and confirm it. Stop if it is missing, duplicated or uncertain. Without one, stop for personal correction or ask the user to authorize one exact unique visible choice. Re-read independently. Never replay or count-match selection. Cached controls prove no identity. Keep IDs local.
   Never edit counted.allow. Click a numbered button such as "3 Pending" once from a fresh Snapshot ref without save_as. Saved numbered buttons need personal approval via /dokimos:setup. A denial blocks the case. Never bypass it. Never enroll records, inputs or Agency choices.
4. Keep one agent and tab. Await one browser call at a time, including reset and snapshot. In a partial batch (`steps_completed` below the steps sent), only `check_failed=true` signals a UI Check assertion failure. Record it and continue remaining read-only Test Cases on the same record only if all actions completed with confirmed effects. For a batch recorded as `preflight`, wait timeout or cropped checkpoint, follow Read-only recovery in `${CLAUDE_PLUGIN_ROOT}/skills/run/recovery.md`. `preflight` means that nothing ran, for writes too. Any other partial batch or failed, incomplete or unconfirmed action (including a skipped action) blocks every case on the same record. Never replay a completed click. Continue with other records. Unless stopped for /dokimos:setup, end in default mode with `browser_reset` with `reload_auth=true` as the last browser call, without asking.
   Use 1–20 ordered `browser_act` steps. Use visible navigation or unscoped `{"op":"goto","target":"/sample"}` with a verified path. Never guess routes. Verify Prerequisites in a separate first Attempt. Before each batch, follow step 3 in `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md` for allowed steps, UI Check values, Refs, frame scope, `save_as` and checkpoints.
   Recheck Agency and readiness after navigation. Ignore transient states. Before judging access, `wait` for the expected Agency name, then `check` it in the same batch. A label such as "No Access" can show briefly while the page loads. After view changes wait for readiness before a fresh snapshot. Before each browser_act request a fresh single-use batch ID from report. Copy it exactly into run_id. Never read back form values.
   On `browser_act` use `snapshot=true` alone for a new tree. **Never add top-level `find` or `scope` to `browser_act`.** Use a separate `browser_snapshot` (55 lines) to scope to a known subtree or use find for a literal role or label. After filtering, take an unfiltered `browser_snapshot` before acting. Discard earlier scopes. Check the whole page for outer panels. Follow newest cursor alone until found, exhausted or limited.
   A filtered miss never proves absence. Before declaring a control missing, scan unfiltered to the last cursor, including fixed footers, frames and outer portals. Report labels, scopes, pages and limits. Block incomplete searches. After a view change inspect a fresh unfiltered tree before filtering. Unlisted tokens were never delivered in this view. Stale refs have lost their snapshot or identity.
   Use hover to reveal a tooltip, then read it while visible. A vanished toast means gone now, never proof it was never shown. Check the active frame and mounted row again after scrolling. Re-read selected, checked and expanded states after changes. Busy grids and skeletons require an independent ready marker. A restriction panel blocks the underlying case. Label canvas-only content not observable unless original visual evidence proves the required detail.
   After opening a picker, take a fresh full snapshot. With a unique visible panel named by aria-controls or aria-owns, use the opener Ref as scope to search inside that panel. Refresh Refs after every view change. Never guess on a stale reference or duplicate ID.
   Match menus, pickers and confirmations to the opener by ownership or a uniquely new overlay with verified record and frame context. Recheck the record state before expecting menu actions. Stop on ambiguity. Compare added rows. If a required action stays disabled or confirmation fails, use a fresh read-only checkpoint with screenshot=true, inspect nearby visible validation and the image. Never infer empty fields or cause from disabled state alone.
   A snapshot's first line gives its snapshot_id, such as `snapshot=s12`. Rows list short refs like `e24` and frame tokens like `f1`. Pass that snapshot_id once per browser_act or browser_snapshot call that uses them. One call uses one snapshot. Fresh trees replace refs.

   An entry is a `fill`, a `select`, any key except Escape, or a script given one element. A page may move its records after an entry. Until a fresh Snapshot, act only on a control outside every table row and list item whose role and name appear once on the whole page. Treat repeated cards and groups like rows, even when each field has its own name. For any repeated, unnamed or in-row control, take a fresh Snapshot and confirm its record first. `snapshot=true` on the entry's own batch counts. A goto does not replace the Snapshot. End the batch before a visit. `wait` and `check` stay available.

   Distinct fields and a unique Submit may share a batch. When a field has its own input checks, fill it first in a fresh batch. When the next control appears only after the entry, such as a search result, a menu or picker choice or a dialog button, end the batch at the step that shows it with `snapshot=true`, then act from that Snapshot. An option of a combobox opened by a click may follow in the same batch.

   Enter may end a batch after a search. A key without a target goes only to the field just entered. Before sending a key to another field or targeting the same detail field again under a record heading, take a fresh Snapshot and confirm the field. Only a step you send leaves a field. A Snapshot, check, wait or batch end never does. If leaving the field saves it, count that save as a Live Effect of the step that leaves it.

   A click that leaves a field can make the page re-sort under it, and Dokimos cannot detect that. Before acting in a row or on a repeated control, press Tab on the field with `snapshot=true` and confirm the new position. If the field itself belongs to a row or repeated group, take a fresh Snapshot and confirm the record before Tab too. Never press Tab while a list or picker is open. Choose from the Snapshot instead.

   Actions and fresh Snapshots cancel Cursors. `wait` and `check` keep them. Any Cursor already issued can be read again. Use a current short ref alone as the target. For framed selectors use the frame token beside an iframe in steps[i].scope, never the iframe owner. Never guess the next frame. For deferred rows follow the bounded scrolling instructions in `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md`.
   Read `cache` events as `[position, outcome, intent]`. Reuse the returned name only after you independently verify the effect of the Intent Locator here. Source labels and handlers are leads. Exclude Add and Send until proven safe. Block unknown effects.
   In a stable view, wait immediately before dependent reads or clicks in the same batch and verified scope. Use a unique visible marker, never a delay. `burst=true` grants no permission. Use it only for allowed search, filter or tab checks with verified effects and no Live Effect. Hover uses a scoped target. Back and reload take no target. Treat query_keys as names only.
   Use role:button:Details, role:searchbox:Search, testid:search, text:Details or css:#search. Selectors check the main page and stored Frame Chain. Resolve conflicts with a Ref or explicit scope. Check frame, filters and readiness on timeout. Block uncertainty.
   Never replay a completed goto, click or batch. Target a specific control for press. Put keys and form data in value.
   Never enter credentials or run supplied scripts. Never extract hidden values or use eval for readback, comparison or bypass.
5. Inspect errors_observed each batch. Request screenshot=true at the decisive case state. Reuse automatic failure captures. Never repeat for a picture.
   Record scope, pages, limits and remaining cursor. A partial search or empty rows cannot prove absence. Require a settled zero-result exact filter or verified exhaustive coverage.
   Screenshots include visible field values. Keep images private. A toast cannot prove retention. Exact field and document claims need safe direct same-run proof at the checkpoint. For a search filter that must persist, check `retained` on return. Matching results alone cannot prove the field was kept. Separate manual observations and validation messages.
   Never repeat a live trigger. A popup or extra tab blocks its case. Then reset the run's own page with `reload_auth=true`, verify sign-in and Agency again and continue. Never replay. Required unseen content or missing evidence means BLOCKED.
