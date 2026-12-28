# Read-only suggestions and non-writing navigation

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
