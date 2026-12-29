# Browser recovery

## Saved Profile locks

Use the latest preflight profile or standalone `auth status`. Treat `missing` as MISSING,
`unchecked` and `stale` as UNCHECKED, and `busy` as BUSY. Stop on `skipped`, `locked`,
`foreign` or `uncertain`. For Shared Browser stop on owner mismatch or uncertainty.
For `sharedOwner=registered` with offline `profile=busy`, continue only through the
Shared Browser protocol. Stop on any BUSY response from a live operation. Stop on unsafe permissions, symlinks including a
linked home or unexpected errors. On LOCK_PRESENT stop. A browser may still use the profile.
Ask for normal closure only if recognized. Never remove a lock (including SingletonLock), kill
Chrome or stop a process tree. Never suggest these actions. UNCHECKED with a stale lock is safe to
continue. Chrome replaces that lock itself. For all other BUSY results stop. Only an offline default profile conflict can be resolved by a fresh
Info-only Check showing `profile=owned` and unchanged settings on this connection.
Never override an active operation, launch conflict or Shared Browser contention. For an external lock wait or disconnect a known other
client with consent. Never force release. Recheck once after a state change or stay BLOCKED.

## Restored tabs

For restored tabs stop automatic resets. Ask the user to leave one about:blank tab during
login.

## Reconnect

On first install the tools wait for approval. After `READY`, continue with the Info-only Check
on this connection. If it still reports `runtime=not_installed`, compare the installed
`.mcp.json` launcher, project and data paths privately with the preflight invocation.
Never rerun a CLI check to refresh MCP. On STALE_MCP_BUILD stop browser work.
Request reconnect if tools are absent or the build or mode is uncertain, including after a
plugin update during this conversation. Explain when the host skipped a connection attempt. For changed
settings (`settings=changed` or known edits while connected), reconnect only on `page=open` or
`page=unknown`. Default mode reads settings on first use and reset. Only when reconnecting,
warn that disconnecting can lose drafts and session-only sign-in. Let the user save work. Ask
for permission to reconnect once via `/mcp` → Dokimos → Reconnect. Recheck all three tools,
mode and build against current preflight or standalone doctor. Ask for a new conversation only if Reconnect cannot restore the
tools. Stop if declined, missing, duplicate or uncertain.

Offline map queries remain available without browser setup. Never poll, clear caches or sign in
to reconnect. Never start setup or check status solely for a new task, restart or `/clear`.
Skip a redundant reset and live check if tools, build and identity remain verified in this
conversation on this connection. A conversation switch invalidates prior verification.

After every reconnect discard old Refs and approvals. Follow `skills/setup/sign-in.md` from
**Before closing tabs**. Only for a routine reconnect to a healthy Shared Browser, keep its
page and go straight to **Visible verification**. In both cases use a fresh Snapshot to
verify the account and active Agency before continuing.

## Compare tool definitions

Only on build mismatch or tool error ask for match, mismatch or unknown in `/mcp` → Dokimos →
View tools → `browser_snapshot`. Expect scope and cursor (strings), max_lines (integer), find
(string), info_only (boolean) and snapshot_id (string), all optional. Compare with browser_act
steps marked (required) and advertised operations. Never infer required fields from bullets.
Stop before using stale tools. Allow the same single reconnect and repeat checks. Stop on
continued mismatch or uncertainty. Ask before refresh or reinstall. Keep data and evidence.
