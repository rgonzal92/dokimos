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
   Include evidence for Exclusions and unresolved Gaps, questions and next actions.

```json
{"kind":"start","command":"test","ticket":"ABC-1","criteria":["AC1"],"pages":["/items"],"cases":[{"id":"C1","intent":"CHECK BEHAVIOR","criteria":["AC1"],"pages":["/items"],"prerequisites":["Viewer"]}],"selected":["C1"],"gaps":[],"exclusions":[],"questions":[],"actions":[]}
```

2. Record each Attempt before acting. Increase attempt on a new Attempt.
   Include redacted reproduction steps, approvals, conditions, checkpoint and
   prior observations in note. Set authorized only for permitted actions and
   verified only after checking every prerequisite. Omit unknown fields.
   On a blank page, verify identity and readiness with a separate Attempt
   on the first selected case. Use rule `Prerequisite`, `authorized:true` only
   for approved read-only access, `verified:false`, source for the setup
   requirement and expected for the role and Agency. Request a batch as in
   step 3 with revision `pending` if unknown. Only safe goto, wait, check,
   scroll and field_state are allowed. This Attempt never earns a verdict.
   Stop on identity mismatch. Once verified, start a new Attempt with
   `Current`, the confirmed expectation and fresh evidence for the actual test.

   For all three commands, check each shared rule against the current personally
   approved Requirement or direct user rule once for its dependent cases. Recheck
   on changes to source, approval, scope, role, data, settings or deployment.
   Record the review reference in source on each dependent decision. Use rule
   `Current` for equivalent meaning, `Gap` for revoked, conflicting or unclear
   authority, including edited user attribution. A saved plan cannot confirm itself.
   For changed meaning use `Stale Case`, preserve the original row and expected,
   and propose a replacement in note (limit 10 → 20 means test 21 instead of 11).
   Never request a batch for either blocked state. Continue independent checks
   and consolidate replacements and questions at the end.

   If Intent was UNCONFIRMED, set `confirmed_intent` only after the user
   confirms the goal. Record that answer in note. After a deployment change
   prior results need fresh safe proof. To supersede a failure include
   `deployment_fix` with evidence linking the new revision to the correction.
   Never replay a Live Effect for coverage.

   For a safe read-only suggestion, use rule `Suggestion`, source for the basis,
   expected for the proposed rule, and include revision, checkpoint and verified
   conditions before observing. Only safe goto, wait, check, scroll and field_state
   are available. Hold its assessment until the end question. If the user confirms
   this exact rule in this run, reverify the context and include it in assessment,
   e.g. `"confirmation":{"expected":"Items visible","revision":"abc","checkpoint":"Items","conditions":"Viewer"}`.
   Otherwise block or collect fresh safe proof in a new Attempt. Confirmation
   grants neither Intent nor permission for Live Effects.

```json
{"kind":"decision","case":"C1","attempt":1,"rule":"Current","note":"Viewer verified, open Items read-only","expected":"Items visible","source":"AC1","authorized":true,"verified":true}
```

3. Immediately before **each** browser_act, request a batch with the verified
   application revision and a stable redacted record alias. Use its printed
   single-use ID as run_id. Never switch alias to bypass uncertain effects.
   Use the same RUN, case and attempt across related batches. Capture the decisive
   checkpoint with screenshot=true on the final batch.

```json
{"kind":"batch","case":"C1","attempt":1,"revision":"abc","record":"item1"}
```

4. Assess immediately after the last observation. Use its exact batch ID.
   Inspect pixels for the claimed checkpoint. Set decisive false for a crop,
   missing interval, partial action, missing proof or uncertain state.
   Use match, contradiction or uncertain. A failed UI Check alone cannot
   establish contradiction. Include explanation only when evidence accounts
   for every unexpected count. Never replay for missing proof.

```json
{"kind":"assessment","case":"C1","attempt":1,"batch":"b.example.RUN","actual":"Items visible","conclusion":"match","decisive":true}
```

   Before assessment, follow Recording Findings in
   `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md`. Add a confirmed
   `finding` ID with `match_basis` for each affected case. Include redacted
   reproduction steps and every symptom in actual. For incidental observations,
   assess the case expectation separately. Set `relevance` to `unrelated` with
   cited `exclusion` evidence or `unknown` when unclear. Unknown relevance blocks
   PASS. When the same check exposes more defects, include `incidentals`
   as separate redacted strings with each ID, match basis and Exclusion.
   Leave uncertain symptoms separate and use unknown for unclear relevance.
   Use `cause` only with separate `independent_evidence`.

   Record reset counts outside cases with `{"kind":"review","counts":{"unassigned_http":1}}`.
   Include `evidence` only when every count is explained. For resolved Gaps
   and questions use their exact original text and cite the answer, e.g.
   `{"kind":"review","resolved":["Which role?"],"evidence":"User confirmed Viewer"}`.

5. Omit `--record` and its argument to render Markdown for recovery or the final
   response. Report its totals and verdicts unchanged. Only test grades a ticket.
   State observed limits for hunts. Do not rerun actions or update Findings
   when rendering. Read legacy Markdown directly without regrading.

## Execution faults

Stop after three consecutive distinct cases blocked by the same confirmed automation or environment problem. Count repeated Attempts once. PASS or confirmed FAIL resets the count. Continue safe independent checks across a shared defect. Pause on unclear causes.

Record execution problems before the next Attempt using the same launcher and `report RUN --record` with single-quoted JSON such as
`{"kind":"fault","case":"C1","attempt":1,"category":"automation","cause":"missing-list","basis":"Snapshot lacks required list selector"}`. Use a stable cause ID and independent evidence. Similar wording or a failed UI Check alone proves no cause. Use automation or environment for confirmed shared faults, safety for immediate stops when storage is safe, independent for isolated blocks. For unknown causes record unknown and pause until investigated, then append the confirmed classification for that Attempt. Never replay uncertain actions.
