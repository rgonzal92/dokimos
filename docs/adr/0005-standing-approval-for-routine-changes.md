# 5. Authorize routine staging changes with a trusted write policy

Status: Accepted. This replaces the earlier standing approval settings.

A plan describes what to check. An empty `[policy].allow_writes` grants
nothing. Reviewed standing grants apply in a trusted workspace, including
`live` with verified account and role markers and a configured scope marker
when scope is specified. Permit only the listed routine `create`, `edit`, `save` and
`cleanup_owned` operations. Check the configured role, scope and all
Start Check context markers against the live page. A `target_scope`
names the expected selection and grants no access.

Bind the preparation to a fresh Snapshot row, visible record, control,
initial state, expected change, run, build and application revision. Use
`control_role` when the named control has a different role from the
default button. Claim the action before dispatch. An uncertain change
must never be replayed.

Shared Browser sessions and shared settings require personal approval.
So do commands, sends and other effects outside the policy. Recheck the
target on restoration. For shared state require server-side version
comparison, a changed version and a matching operation receipt. For
owned records check ownership and version before recording cleanup.
Preserve pending cleanup on disagreement or uncertainty.
