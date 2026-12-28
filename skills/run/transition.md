# Transitions and field retention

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
