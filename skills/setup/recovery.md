# Browser recovery

## Saved Profile locks

Use the offline Saved Profile status from `auth status`. Stop on unsafe permissions, symlinks including a
linked home or unexpected errors. On LOCK_PRESENT stop. A browser may still use the profile.
Ask for normal closure only if recognized. Never remove a lock (including SingletonLock), kill
Chrome or stop a process tree. Never suggest these actions. UNCHECKED with a stale lock is safe to
continue. Chrome replaces that lock itself. On BUSY stop unless the Info-only Check confirms
`profile=owned` on this connection. For an external lock wait or disconnect a known other
client with consent. Never force release. Recheck once after a state change or stay BLOCKED.

## Restored tabs

For restored tabs stop automatic resets. Ask the user to leave one about:blank tab during
login.

## Reconnect

On first install the tools wait for approval. After `READY`, continue with the Info-only Check
on this connection. If it still reports `runtime=not_installed`, stop and repeat `--check`.
Request reconnect if tools are absent or the build or mode is uncertain, including after a
plugin update during this conversation. Explain when the host skipped a connection attempt. For changed
settings (`settings=changed` or known edits while connected), reconnect only on `page=open` or
`page=unknown`. Default mode reads settings on first use and reset. Only when reconnecting,
warn that disconnecting can lose drafts and session-only sign-in. Let the user save work. Ask
for permission to reconnect once via `/mcp` → Dokimos → Reconnect. Recheck all three tools,
mode and build against doctor. Ask for a new conversation only if Reconnect cannot restore the
tools. Stop if declined, missing, duplicate or uncertain.

Offline map queries remain available without browser setup. Never poll, clear caches or sign in
to reconnect. Never start setup or check status solely for a new task, restart or `/clear`.
Skip a redundant reset and live check if tools, build and identity remain verified in this
conversation on this connection. A conversation switch invalidates prior verification. After
every reconnect recheck visible sign-in and the active Agency. Do not reset a healthy shared
page just to reconnect.

## Compare tool definitions

Only on build mismatch or tool error ask for match, mismatch or unknown in `/mcp` → Dokimos →
View tools → `browser_snapshot`. Expect scope and cursor (strings), max_lines (integer), find
(string), info_only (boolean) and snapshot_id (string), all optional. Compare with browser_act
steps marked (required) and advertised operations. Never infer required fields from bullets.
Stop before using stale tools. Allow the same single reconnect and repeat checks. Stop on
continued mismatch or uncertainty. Ask before refresh or reinstall. Keep data and evidence.
