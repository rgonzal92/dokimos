## Read-only recovery

Render `report RUN` without `--record`. Confirm the failed batch ID and
its recorded error. A zero step count or timeout message alone proves
nothing. Apply all stop rules first, including Execution faults in the report guide.

- `read_interrupted` means a read-only batch stopped before completing its first step.
  Keep that attempt blocked. Require a new read-only attempt, a fresh batch and fresh proof.
  A completed-step count of zero on a write cannot establish that nothing happened.
  Only proof of rejection before dispatch can release that lock here. No free-text override.
- `auth_navigation` or `auth_read` interrupted a read. Stop for sign-in,
  verify the renewed session and record before a fresh read. Never repeat a
  navigation automatically. A safety fault still ends the run.
- `preflight` confirms rejection before any step ran, for reads and writes
  outside a protected flow. The record stays unlocked. Start recovery with a fresh read only. On a blank tab start with goto alone only when no
  navigation began. If a check-only batch reports several matches, verify
  `preflight` in the report before trying a fresh Ref. If the message asks
  for one action per batch in a row, follow that in the later acting Attempt. A partial batch
  with an execution error stays locked.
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

For each of these errors, preserve the failed Attempt as BLOCKED. Record the fault
and its basis. With verified continuity take one fresh Snapshot on an open
page. Recheck sign-in, Agency, route, record and frame. Keep the same case
and record alias, increase `attempt` in a new decision and request a new
single-use batch ID. For targeting errors, correct the scope or Snapshot ID
once. Keep the assertion unchanged. Use only permitted read-only steps until
successful. A write there is refused with `read-only Attempt`. The same
batch still accepts a permitted read. **End that Attempt before acting.** For example, after a
rejected read in Attempt 1 and a successful correction in Attempt 2,
verify Prerequisites and record a new authorized decision for Attempt 3.
For a transition, capture the starting state again in Attempt 3 using
checks or waits before navigating. Keep both images in Attempt 3.
If the trigger may already have run, stop. Never bypass a locked record
or replay uncertain actions.
