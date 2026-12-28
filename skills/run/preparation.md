# Preparing a Designated Test Record

Use this only if an authorized, complete read-only search found no suitable
staging record. Use existing data first. A partial list cannot establish
absence. For a missing condition or record-specific setting, require a row
the user designated or an agreed selection rule identifies. Confirm the
intended change, every Live Effect and cleanup first. Unknown effects or
uncertain designation block preparation. Never automate permission, security
control or production changes.

Use a separate `Preparation` decision with the protected case's `live`
markers, including unique `identity` and original public `state`. Cite the
designation in `source` and search, change, secondary effects and cleanup in
`note`. Set `verified` and `authorized` only after checking the prerequisites
and approved scope. Set `expected` to the intended state. For example,
add this object inside `live` for a designated draft order.

`"prepare":{"record":"sample","designation":"user","button":"Save","effects":["save","send"],"after":"Pending","cleanup":"restore"}`

Use `designation` of `user` or `rule`. List each distinct effect from
`save`, `create`, `edit`, `send`, `command` and `delete`. Use `cleanup` of
`restore`, `manual` or `none`. Include the reason if no cleanup is needed.
No decision, plan, expectation or designation grants permission. Only
the matching Standing Approval can cover routine staging saves, creates
or edits. Shared Browser has none. Send the protected batch for that
record. If permission is missing, the refusal names the digest and nothing
runs. Then finish independent work and ask once for
all missing decisions. Show the exact target, effects and cleanup with each
digest. Only the user may add approved digests, one per line, to
`~/.local/share/dokimos/effects.allow` (owner only, mode 0600). Recheck
all conditions before sending the batch again for unstarted work.

Use one click alone on the exact `role:button:Save` or other named button
with the full current row Ref as step scope. Omit burst. Dokimos checks
the resulting visible state in that row. No verdict comes from preparation.
Recheck dependent conditions in fresh Attempts. For authorized cleanup
make a second Preparation on the same case, record and revision. Include
`"restore":"ORIGINAL_BATCH_ID"` in `prepare`, use the confirmed state as
the starting state, target the original state and use `"cleanup":"none"`.
Name the actual button and effects. A matching Standing Approval can cover
restoring a non-shared record that Standing Approval prepared in this same run
when the cleanup uses only allowed routine effects (`save`, `create` or `edit`).
Restoring with `delete`, `send` or `command`, restoring a shared setting, or
restoring a record prepared with `effects.allow` still requires separate
personal approval.
Never infer deletion or automatically undo or repeat a change. On conflict,
interruption or missing confirmation preserve the redacted reference and
outstanding cleanup. Apply all existing stops.

## Shared settings

Automate only a public On/Off display setting on staging. Require the user
to confirm the application's contract before approving each effect. Its
server must reject stale versions at write time, advance the version by
one without reuse, and return a unique receipt for this operation only on
success. A visible value or version alone cannot establish this. If unsure,
leave it unchanged. Never automate production, permissions or security
controls. No Standing Approval applies.

List the setting alias in each dependent case's `shared` array at start.
Use Preparation above with user designation, a visible `ready` label
containing “Staging”, the setting name as `identity`, and its original
`state`. Show the exact Agency, name, change, version and cleanup for
approval. For example, for Compact rows currently Off, add this to `prepare`.

`"shared":{"protection":"staging-display-cas","version":["#version","v7"],"receipt":["#receipt","initial"],"operation":"apply"}`

Require one visible row button named `Compact rows On v7 apply` with that
exact text, value, version and application-issued operation ID. Use only
public labels, save or edit effects and `cleanup` of `restore`. Verify
`setting_result` and recheck all four markers in `live.settings` for every
dependent action. For a separately approved restore use the verified version
and receipt and a new operation ID. Recheck prerequisites after either
change. On conflict or interruption keep the batch reference for manual
recovery. Never retry. Continue independent cases unless a stop applies.
