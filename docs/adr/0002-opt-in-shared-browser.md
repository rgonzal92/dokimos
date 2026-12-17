# 2. Let one project browser outlive its connection on native Linux

Status: Accepted

[ADR-0001](0001-tool-first-mcp-architecture.md) still applies by default. Reopening a profile cannot preserve a live page or session-only cookies. For an explicit opt-in, a separate local process keeps one visible Chrome context and one page across ordinary tool disconnects. Only one client can drive it. Sign-in, live verification and release run only while it is idle.

The private socket limits access to the same operating-system user and project. It cannot protect against hostile code under that account. Later clients can see earlier drafts, history and workspace choices. They do not inherit live control references or task approvals. WSL is not qualified. Actual Claude Code exit and `/clear` behavior remain unverified.

Save work and request a normal release before shutdown or upgrade. A leftover marker or uncertain exit can permanently block sharing. Never infer that an owner died from a lock target. Setting `shared = false` and reconnecting returns to the separate default profile without closing or repairing the shared one. Confirm shutdown and remove the setting before downgrading.
