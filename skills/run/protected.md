# Live markers and protected batches

Keep `record` on the batch. For initial discovery and verified visits
omit `live` from the `Prerequisite` decision and omit snapshot fields.
Use a plain batch for discovery and `batch.visit.live` for visits.
Supply `live` on each protected business decision. Example:
`"live":{"route":"/items/:id","account":["#account","Sandbox"],"role":["#role","Viewer"],"ready":["h1","Orders"],"context":{"tenant":["#tenant","Acme"]},"identity":[".order","Sample"],"state":[".state","Pending"]}`.
Each pair names one safe selector (CSS ID, class, tag, or `[data-testid="..."]`)
and its exact visible public label. Use at most 20 distinct selectors. Keep account,
role and any configured `context` scope markers in the top document (omit `context`
for single-tenant applications). Check `ready` and any `flags` and `settings` lists
of pairs in the target document. For a frame include its exact
`frame_origin`, such as `https://example.test`. Use `identity` and `state`
together inside the chosen row or list item. The identity must be
unique in that document. Omit both for page checks.
Never include personal names, private IDs or field values.

If a comparison check depends on visible markers in the same document, list the
relevant visible marker pairs in `comparison` (1 to 10 pairs) and cite their origin
in `note`. Never inspect hidden fields or infer hidden inputs from the result. If
safe public proof is unavailable, block this case.

On each protected business batch add the current `snapshot_id`. Include the full
frame and row Refs when applicable, e.g.
`"snapshot_id":"s12","frame":"s12:f2","row":"s12:f2e6"`.
Keep one redacted record alias. Use explicit selectors with the full
row Ref as each step's `scope`, otherwise the frame Ref, otherwise omit
scope for the top document. Use only UI Checks and at most one separately
authorized final click on a unique visible enabled control. Keep the
stricter read-only rules in step 3.
These checks grant no permission, including in a Shared Browser.

**Live Prerequisites for protected cases.** Search within the authorized
environment and configured scope first. Use read-only filters only where step 3 allows
them. Prefer an existing suitable record. Verify the selected row, state,
frame and unique ready marker in a fresh unfiltered Snapshot. A source
condition or saved locator only suggests where to look. Inspect
conditional controls with UI Checks. Never trigger them for discovery.
Check the alternate state and authorized role separately. Check menus
in their actual document after opening them safely.

Recheck before every dependent step. Discard the selection on navigation,
reset, reconnect, sign-in or any change to identity, settings, configuration
or deployment. Obtain fresh evidence before continuing. Keep selection
rules only after repeated success within the same scope. Revalidate on
every use and retire stale rules. Never save live record values for reuse.
Stop for uncertain sign-in, account, scope or configuration. With a
confirmed safe session, a missing role, flag, marker or suitable record
blocks only dependent work. Continue independent checks under Execution
faults. Never replay an uncertain action.

## Verified read-only shortcuts

Only for independent CHECK BEHAVIOR designated by the user this run.
Verify current account, role, configured scope and readiness. When a visible
top-level revision marker exists, include `"release":["#build","abc"]` matching
the batch (otherwise supply the verified configured or deployment revision).
Retain every safety, fault and capture rule.
Use ordinary checks if ineligible. On divergence stop, inspect the report
and last completed step, preserve the first failure and never replay.

### Open one record

Only for incidental navigation. Test links, filters, history and prescribed
journeys via the actual path. Require one declared route with one :id and
a current Playwright example. Use only explicitly designated positive public
IDs up to nine digits. An example grants no permission.

Verify permission and markers first. Pair one Prerequisite decision per
visit with its batch. Use the exact approved path. Omit stale refs.
Only for a discovered frame add its unique #id in visit.frame and exact
frame_origin in visit.live.

```json
{"kind":"decision","case":"C1","attempt":2,"rule":"Prerequisite","source":"User this run","expected":"Open /items/1073","note":"User authorized this read-only visit","authorized":true,"verified":false}
```

```json
{"kind":"batch","case":"C1","attempt":2,"revision":"abc","record":"sample","visit":{"number":1073,"example":1042,"selector":"#number","live":{"route":"/items/:id","account":["#account","Sandbox"],"agency":["#agency","North"],"role":["#role","Viewer"],"release":["#build","abc"],"ready":["h1","Orders"]}}}
```

Send it as `plan` with screenshot=true and only these matching steps.

```json
[{"op":"goto","target":"/items/1073"},{"op":"wait","target":"css:h1"},{"op":"check","target":"css:#number","value":"text=1073"}]
```

Inspect the destination, checks and counts. Arrival proves no business result.

### Two or three independent cases on one row

Require selected protected cases with identical known prerequisites, one
current rule each, no open decisions, one verified row, distinct UI Checks
and no effects. Exclude transitions, preparation, sampling, recovery,
reopened decisions, Jira or General QA authority, dependencies and any need
for judgment between cases.

Use the first case's Current decision with source `User this run`, verified
and authorized, live identity, state, release and a note valid for all.
Use a fresh full snapshot. Send one checks record as `plan` in place of batch.
Match each sole criterion exactly. Verify each permission and independence.
In a hunt, give the common verified `conditions` and use each specific
expectation as its own checkpoint. For the example below, set
`"checkpoint":"Paid"` on the first decision. Dokimos uses “Save available”
for the second. Use separate checks if the actual checkpoints differ.

```json
{"kind":"checks","batch":{"case":"C1","attempt":1,"revision":"abc","record":"sample","snapshot_id":"s7","row":"s7:e4"},"items":[{"case":"C1","attempt":1,"expected":"Paid","target":"css:#status","value":"text=Paid","authorized":true,"independent":true},{"case":"C2","attempt":1,"expected":"Save available","target":"css:#save","value":"enabled","authorized":true,"independent":true}]}
```

Add screenshot=true and the same snapshot_id to the call. Send one check per
item in order with the same target and value and the row as scope. Include
frame and frame_origin as above for framed rows. Inspect each returned
entry and its counts. A clean mismatch may precede independent
results. Assess each separately with its own batch ID. Never grade
unattempted cases or resend a group.
