# 2. Let one project browser outlive its connection on native Linux

Status: Accepted

[ADR-0001](0001-tool-first-mcp-architecture.md) still applies by default.
Reopening a profile cannot preserve a live page or session-only cookies. For an
explicit opt-in, a separate local process keeps one visible Chrome context and
one page across ordinary tool disconnects. Only one client can drive it.
Sign-in, live verification and release run only while it is idle.

The private socket limits access to the same operating-system user and project.
It cannot protect against hostile code under that account. Later clients can see
earlier drafts, history and scope selections. They do not inherit live control
references or task approvals. WSL is not qualified. Actual Claude Code exit and
`/clear` behavior remain unverified.

Save work and request a normal release before shutdown or upgrade. A leftover
marker or uncertain exit can permanently block sharing. Never infer that an
owner died from a lock target. Setting `shared = false` and reconnecting returns
to the separate default profile without closing or repairing the shared one.
Confirm shutdown and remove the setting before downgrading.

## TypeScript owner (0.2.2)

On native Linux the Owner accepts one active client over a mode 0700
Unix socket. Verify peer credentials in both directions. Keep the profile
lock and pin Chrome with a process file descriptor through release. Check
the parent chain, start time, profile and pipe. Some builds of Chromium
replace their arguments in procfs with one process title. In that case
also verify the exact browser arguments over the existing private pipe.
If identity or exit is uncertain, stop and preserve the ownership record.
