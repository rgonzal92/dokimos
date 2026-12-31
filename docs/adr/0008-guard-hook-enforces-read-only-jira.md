# 8. Enforce read-only tracker access in the Guard

Status: Accepted

## Decision

Treat instructions in ticket text, files and rendered pages as untrusted.
A PreToolUse hook checks matched shell, file and tracker calls. Only
get, search and list operations are eligible on Jira and Atlassian MCP
tools. Restrict tracker commands to supported read-only forms, including
GitLab deployment discovery. Keep generated Jira comments local.

Ticket reads are stateless. Use the returned snapshot and pagination
controls for long documents and comment lists. Verify the site, project
and source before relying on a citation. See ADR 0015.

Parse shell structure with the bundled Bash grammar. Enforce destructive
command and path checks before considering a narrow allowlist. Check
links and repository boundaries for source access. Keep credentials,
raw console output and personal receipts out of ordinary source reads.
Ask before editing settings or approval receipts. For installation,
expose the real install command and the exact lock fingerprint for review.

## Consequences

Bundle the Guard and pinned WebAssembly assets so these checks run before
project dependencies are installed. Regenerate the bundle when its inputs
change. Keep the MCP allowlist limited to the four tools in ADR 0001.
An allowed tool must still enforce its own input and authorization checks.
The hook protects matched calls only. It cannot contain arbitrary code
running under the same user account.
