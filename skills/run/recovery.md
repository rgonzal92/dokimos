## Read-only recovery

Render `report RUN` without `--record`. Confirm the failed batch ID and
its recorded error. A zero step count or timeout message alone proves
nothing. Apply all stop rules first, including Execution faults in the report guide.

- `read_interrupted` means a strictly read-only batch stopped (before or after
  step 1, on a missing-screenshot timeout, or on a verified-valid HTTP 401).
  Keep that Attempt blocked. Require a new read-only Attempt, a fresh batch and fresh proof.
  A completed-step count of zero on a write cannot establish that nothing happened.
  Only proof of rejection before dispatch can release that lock here. No free-text override.
- `auth_navigation` or `auth_read` interrupted a read. Stop for sign-in,
  verify the renewed session and record before a fresh read. Never repeat a
  navigation automatically. A safety fault still ends the run.
- `Nothing was sent or saved` means that no step ran and no entry was added.
  The Attempt number and `snapshot_id` stay usable. Correct the targeting or
  arguments and send the call again. For a stale Ref use the returned Snapshot.
  Keep the same Attempt, assertion and any starting capture. If a check-only batch reports several
  matches, use a unique Ref from the current Snapshot. If an earlier entry may
  have moved records, verify the record before acting.
- `halted` means that the completed steps took effect and the next one was
  never sent. Continue in the same Attempt from the returned Snapshot and its
  new `snapshot_id`. Leave the completed steps out. The record stays usable. A
  halted batch earns no verdict on its own. Even with zero completed steps,
  a recorded halt becomes the latest observation. Before assessment, take a
  fresh Snapshot if needed, verify the record and finish the same Attempt
  with a read-only UI Check and `screenshot=true`. Assess that new batch.
  Never replay a trigger or use an earlier picture to fill the gap.
- A recorded `preflight` confirms the browser stopped before any step was
  sent, but that batch is spent. Use a fresh Attempt. Where
  Prerequisites still hold, it needs no intervening read-only Attempt. If a
  control needs another step to appear, end that batch at the step that shows
  it. If it says that the focus moved or may move, give the key a target.
  Verify the record and any value format before continuing.
- On any other stop, `steps_completed` above zero means that earlier steps ran.
  That record is locked. Never replay those steps.
  Execution errors and safety failures stay locked even at zero steps.
- `wait_timeout` permits a corrected read on the current page, also after
  completed actions in the same batch. It also covers a
  wait that matched several elements. Use one unique Ref and its Snapshot ID
  from the returned Snapshot. If none was returned, take a fresh
  `browser_snapshot`. Preserve the failure capture and completed steps. Never
  repeat goto or any trigger.
- `cropped` means a completed read-only check or wait saved an image that
  could not show the whole target. Use separate read-only checkpoints on
  the same verified record. Never replay the trigger.
- `partial_check_failed` means an assertion stopped a batch containing
  only checks and waits. Preserve the failure image. If that image proves
  a targeting or formatting mistake, record the fault and verify the same
  expectation once with fresh checks or waits. Never change the expected
  values or dismiss a possible defect. If unclear, stop for investigation.

For each of these errors, preserve the failed Attempt as BLOCKED. Record the
fault and its basis, with the category from Recording a fault below. With
verified continuity, use the returned Snapshot if it shows the needed
controls and the page has stayed the same. Otherwise take a fresh Snapshot.
Recheck sign-in, Agency, route, record and frame. Keep the same case and
record alias and send a new decision with a higher `attempt` and its first
batch. For targeting errors, correct the scope or Snapshot ID
once. Keep the assertion unchanged. After a recorded `preflight`, Attempt 2 may act
directly once Prerequisites hold. After `read_interrupted`, `auth_navigation`,
`auth_read`, `wait_timeout`, `cropped` or `partial_check_failed`, use only
permitted read-only steps until successful. A write there is refused with
`read-only Attempt`. The same batch still accepts a permitted read. **End that
Attempt before acting.** For example, after a `wait_timeout` in Attempt 1 and
a successful read in Attempt 2, verify Prerequisites and record a new
authorized decision for Attempt 3. For a transition, capture the starting
state again in the acting Attempt using checks or waits before navigating.
Keep both images in that Attempt. If the trigger may already have run, stop.
Never bypass a locked record or replay uncertain actions.

A successful recovery read can leave the Test Case and run BLOCKED.
Check [activity reviews](reviews.md) for unresolved assigned signals,
including HTTP errors on `read_interrupted` and unfinished requests on
`wait_timeout`. Keep unassigned errors separate. If no permitted review
can resolve the Gap, finish independent work and preserve the report.
Obtain separate authorization for a fresh run to earn new credit.
Never replay an uncertain change.

## Refused batches

A refusal that says `Nothing was sent or saved` adds no observation and changes
no lock. Follow its reason:

- The `snapshot_id` already ran a batch: follow its recorded result in the report.
  With no result, an earlier call may have acted. Treat that action as uncertain.
  Never replay it or call it `independent`.
- Another command is using the report: wait, then send the same call. Record
  no fault.
- An action already ran under another `batch.revision`: never repeat it. If the
  application did not change, copy the earlier revision exactly for any other
  authorized step. An assessed case stays read-only. Never reword a revision
  between Attempts. The refusal needs no fault.
- The Dokimos build differs: stop and reconnect through /dokimos:setup. If the
  same call is still refused, start a new Attempt.
- The steps do not match: correct them to what the batch and decision allow,
  then send the call again. Record no fault.

## Reconciling state and saving verified facts

- **Independent readback:** Verify saved server state after writes or uncertain interruptions with
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" readback "<URL>" [--expect "<context>"]`.
- **Owned records:** Inspect records created in the current run with
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" records "<run>"`.
- **Application facts:** List cached observations with `fact list --route "<route>"` (they also surface
  automatically in `map_query` / `context`). Save or invalidate durable verified observations with
  user-confirmed `fact save` / `fact invalidate`. Facts never authorize actions or override ticket criteria.

## Recording a fault

Record execution problems before assessment and before the next Attempt using the same launcher and `report RUN --record` with single-quoted JSON such as
`{"kind":"fault","case":"C1","attempt":1,"category":"automation","cause":"missing-list","basis":"Snapshot lacks required list selector","independent_evidence":"Locator configuration targets a retired identifier"}`. Use a stable cause ID (1–64 ASCII letters, digits, dots, underscores or hyphens, starting alphanumeric) and independent evidence. Similar wording or a failed UI Check alone proves no cause. Use automation or environment for confirmed shared faults, safety for immediate stops when storage is safe, independent for isolated blocks, including a `preflight` refusal. For unclear causes record unknown (blocking that case while allowing independent cases to finish, or reclassifying that active Attempt before moving on). Never replay uncertain actions.
