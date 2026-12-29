# Frames, table rows and negative checks

When `browser_act` returns `route_status="unmapped"`, the top-level address has
no confirmed source match. A frame can show a separately mapped Page. Follow
the verification guide before concluding that a frontend is missing.

Omit top-level `scope` and `find` on every `browser_act`. Omit step scope for main-page
   selectors. Before choosing a frame after `find` or `scope`, get a fresh
   unfiltered Snapshot. Use only its Snapshot ID and listed tokens. Page
   through with the Cursor if needed. Verify each frame level.
   Copy only the frame token printed beside the iframe in that unfiltered
   Snapshot into each selector's `steps[i].scope`. Never infer it from a Ref.
   For an authorized framed selection, copy SNAPSHOT_ID and FRAME together
   before adding the selector and option. Use the actual verified values.
   `{"run_id":"RUN","snapshot_id":"SNAPSHOT_ID","plan":"PLAN","steps":[{"op":"select","scope":"FRAME","target":"css:#time","value":"B"}]}`

In another call, wait for the unique ready marker there and
   check the intended control. Replace FRAME, SNAPSHOT_ID and the example
   selectors with the verified live values. Never change the assertion to pass.

```json
{"run_id":"RUN","snapshot_id":"SNAPSHOT_ID","plan":"PLAN","steps":[{"op":"wait","scope":"FRAME","target":"role:textbox:Amount"},{"op":"check","scope":"FRAME","target":"role:button:Submit","value":"visible"}],"screenshot":true}
```

When a list and its details panel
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

A visible frame may still be outside the approved application. On a frame
approval refusal, verify the module host with the user. Only an approved
application host belongs in `[app].allowed_hosts`. Never add a sign-in host.
After a settings change reset the browser and verify the record again.
