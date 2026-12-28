# New tabs, downloads and exports

- Dokimos closes a tab that the application opens and continues on the original
  page. `tabs` gives its route, HTTP status and private picture. `tab_closed`
  needs no review. To test that Page, open its route with `goto` in the original
  tab. An empty print window or a generated file shows only `about` or `blob`.
- A tab on any other address is closed too. It counts as `popup`, and its address
  is redacted. Explain it before PASS. A requested tab that never appeared also
  counts as `popup`.
- A tab that a person opened, more than five tabs in one batch, or a tab that will
  not close stops the browser. Ask before a reset closes tabs in a visible browser.
- Count only reported download events. Browser-managed temporary files are
  possible. Never read, copy or upload output.
- The user alone can run the offline `pdf-check` command in a separate terminal.
  Never ask for a path, file or text. Record a relayed page count or outcome
  separately as user-provided file evidence. It cannot identify the triggering
  click or change a browser verdict.
- `popup_blob_seen` counts tabs that showed a generated file. A blob can hold any
  content. Never infer a PDF, a successful export or a failed export from it.
- After a stop, check `steps_completed` and never replay. Record
  `unassigned_popup`, `unassigned_download` and similar counts outside cases.
  Never trigger an action or reset just to collect them.
