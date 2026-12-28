# Check Workspace privacy before importing private data

Accepted in 0.2.21.

Installing a runtime can succeed even when the current project's history
cannot be imported. Keep installation separate from Workspace creation.
Both direct `init` and setup require a Git working tree and verified
exclusion before writing private data. Users of ordinary folders must
choose a Git repository or initialize one themselves.

Keep the ledger and rebuildable map separate. An import records
`ledger_imported` before restoring navigation. Record `complete` only
after required navigation commits. Upgrade older receipts without
replaying history and check the map marker even after a rebuild.

Combine local diagnostics in one process to reduce repeated runtime
verification. Keep full file checks because metadata alone cannot prove
the contents of a runtime or its source inputs.
