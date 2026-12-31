# 6. Keep trust and personal approvals outside the project

Status: Accepted

An agent can edit files in the Workspace. A policy there only takes effect
with a matching personal receipt. Store `workspaces.trust` in owner-only
storage outside the project. Each entry binds the real workspace path
and the digest of the exact configuration. Review and trust it again
after an edit. The Guard asks before changing configuration or receipts.

Keep the dedicated sign-in profiles, Shared Browser registry and
`effects.allow` in personal storage. Only the user may add an individual
effect digest. Its scope includes workspace, case, build, revision, target
and effect. Shared Browser grants also bind the Snapshot, frame and row.
A journal entry records how an effect was authorized. It cannot grant
approval to a later action.

Ticket text, source and rendered evidence remain untrusted. Use fenced
output and keep private reports and images in the Workspace. These checks
limit mistakes and injected instructions. Code running under the same
user account still has access to that account's files.
