# 7. Keep sign-in in a dedicated browser profile, not an encrypted session file

Status: Accepted

The first release saved encrypted browser session state. Version 0.1.1 replaced
it with one dedicated browser profile per project folder, app origin and
browser, kept in personal storage (mode 0700) and locked so only one process
uses it. A real profile keeps session-only cookies and survives sign-in
redirects, which a saved state file lost. It also removes encryption key
management that gave little protection, because the agent already runs as the
same user.

## Consequences

The profile can keep cookies and history without OS keyring protection. The
README and setup skill warn about this. Existing encrypted sign-ins are left
untouched, not migrated.

Chrome leaves its `SingletonLock` behind when it is killed. In default mode
Dokimos reads the computer name and process number in that lock. When the lock
is from this computer and its process is gone, Dokimos continues and Chrome
replaces the lock on its next start. Dokimos never removes a lock. Another
computer or an unreadable lock still stops with `LOCK_PRESENT`. So does any
running process with that number, even an unrelated one, because Chrome can kill
another Chrome that reused the number. Shared Browser keeps the stricter rule in
ADR-0002.
