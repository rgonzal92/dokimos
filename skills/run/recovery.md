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
- `preflight` confirms rejection before any step ran, including writes and
  protected flows. The record stays unlocked and needs no separate read-only
  Attempt: start a new Attempt with a fresh batch ID (taking a fresh Snapshot
  first if needed) and adapt the action directly. On a blank tab start with goto
  alone only when no navigation began. If a check-only batch reports several
  matches, verify `preflight` in the report before trying a fresh Ref. If an
  earlier entry may have moved records, take a fresh Snapshot and confirm
  the record before acting. If the message says the page does not show a
  control yet, end that batch at the step that shows it. If it says that
  the focus moved or may move, give the key a target. For a key on a
  different field or a field with its own input checks, start that step
  from a fresh Snapshot. If a value was rejected, verify the accepted
  format and range before continuing.
- On a refusal, `steps_completed` above zero means that earlier steps ran.
  That record is locked. Never replay those steps.
  Execution errors and safety failures stay locked even at zero steps.
- `wait_timeout` permits a corrected read on the current page. It also covers a
  wait that matched several elements. If the message names a listed Ref, find
  that control in a fresh Snapshot and use its Ref there. Preserve the
  failure capture and completed steps. Never repeat goto or any trigger.
- `cropped` means a completed read-only check or wait saved an image that
  could not show the whole target. Use separate read-only checkpoints on
  the same verified record. Never replay the trigger.
- `partial_check_failed` means an assertion stopped a batch containing
  only checks and waits. Preserve the failure image. If that image proves
  a targeting or formatting mistake, record the fault and verify the same
  expectation once with fresh checks or waits. Never change the expected
  values or dismiss a possible defect. If unclear, stop for investigation.

For each of these errors, preserve the failed Attempt as BLOCKED. Record the
fault and its basis, with the category from Recording a fault below. With verified continuity take one fresh Snapshot on an open page.
Recheck sign-in, Agency, route, record and frame. Keep the same case and
record alias, increase `attempt` in a new decision and request a new
single-use batch ID. For targeting errors, correct the scope or Snapshot ID
once. Keep the assertion unchanged. After `preflight`, Attempt 2 may act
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

## Refused batches

A refusal that says `No step of this call ran` adds no observation and changes
no lock. Follow its reason:

- The batch already started: follow its recorded result in the report. With no
  result, an earlier call may have acted. Treat that action as uncertain. Never
  replay it or call it `independent`.
- Another command is using the report: wait, then send the same batch. Record
  no fault.
- An action already ran under another `batch.revision`: never repeat it. If the
  application did not change, copy the earlier revision exactly for any other
  authorized step. An assessed case stays read-only. Never reword a revision
  between Attempts. The refusal needs no fault.
- The Dokimos build differs: stop and reconnect through /dokimos:setup. If the
  same batch is still refused, start a new Attempt.
- The steps do not match: correct them to what the batch and decision allow,
  then send the same batch. Record no fault.

## Recording a fault

Record execution problems before assessment and before the next Attempt using the same launcher and `report RUN --record` with single-quoted JSON such as
`{"kind":"fault","case":"C1","attempt":1,"category":"automation","cause":"missing-list","basis":"Snapshot lacks required list selector","independent_evidence":"Locator configuration targets a retired identifier"}`. Use a stable cause ID (1–64 ASCII letters, digits, dots, underscores or hyphens, starting alphanumeric) and independent evidence. Similar wording or a failed UI Check alone proves no cause. Use automation or environment for confirmed shared faults, safety for immediate stops when storage is safe, independent for isolated blocks, including a `preflight` refusal. For unclear causes record unknown (blocking that case while allowing independent cases to finish, or reclassifying that active Attempt before moving on). Never replay uncertain actions.
