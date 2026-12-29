# Read-only suggestions and non-writing navigation

For a safe read, record a separate Suggestion with its basis in `source`,
   the proposed rule in `expected`, verified `conditions` and the exact
   `checkpoint`. Leave a Gap if any is blank or only `unknown`, `pending`,
   `unverified` or `ambiguous`. Describe literal labels in context, for
   example “The status reads Unknown”. Use a known application revision
   in `decision.revision` and every batch, separate from the Dokimos build.
   Follow the report guide for revision format and source.

   Keep each observation pending until the end question. If the user
   confirms this exact rule in this run, recheck the conditions and
   deployment. Require the same Dokimos build. Assess the case’s last
   batch with the exact original expectation, revision, checkpoint and conditions,
   e.g. `"confirmation":{"expected":"No accessible Delete button","revision":"abc","checkpoint":"Item form","conditions":"Viewer"}`.
   Dokimos supplies the build. Resolve opening questions separately.
   Missing or changed evidence leaves the Attempt BLOCKED. Never replay
   an action to fill a Gap. Confirmation grants neither Case Intent nor
   permission for Live Effects.

```json
{"kind":"decision","case":"C2","attempt":1,"rule":"Suggestion","note":"User requested reproduction. Viewer verified. Read-only access allowed.","expected":"No accessible Delete button","source":"Similar form","authorized":true,"verified":true,"conditions":"Viewer","checkpoint":"Item form","revision":"abc"}
```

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
