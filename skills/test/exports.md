# Popups, downloads and exports

- A popup request can stop actions before the tab opens. Count only reported
  popup or download events. Browser-managed temporary files are possible. Do not
  open a child tab or read, copy or upload output.
- The user alone can run the offline `pdf-check` command in a separate terminal.
  Never ask for a path, file or text. Record a relayed page count or outcome
  separately as user-provided file evidence. It cannot identify the triggering
  click or change a browser verdict.
- Report `popup_blob_seen` separately. It counts popup windows observed at a
  blob address once each. A missing count is unknown. A blob can hold any
  content. Never infer a PDF, a successful export or a failed export from the
  stop.
- A stopped batch may have completed the click. Check `steps_completed` and
  never replay. Record `unassigned_popup_blob_seen` outside cases if it arrives
  later on a blocked action or approved reset. Never trigger an action or reset
  just to collect it.
