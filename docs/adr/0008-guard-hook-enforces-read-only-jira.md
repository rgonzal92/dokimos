# 8. Enforce read-only Jira and safe shell use with a hook, not prompts

Status: Accepted

Skills say never to write to Jira, but a prompt rule alone can be ignored or
overridden by ticket text. A PreToolUse hook, the Guard, checks shell commands,
file edits and Jira or Atlassian MCP tools before they run. It denies Jira tools
other than get, search and list, allows only read `acli jira` commands, denies
`rm -rf` of home or root, and asks before force push, hard reset and edits to
the project settings. The Dokimos Jira client can check sign-in, view a ticket,
list comments and list attachment metadata.

The Guard runs under system Python (`python3 -IS`) with a 5-second timeout,
outside the plugin environment, so it works before setup and cannot be changed
by installed packages. It must stay small and import little, because it runs
before every matched call.

## Considered options

- Jira REST or the Atlassian MCP server for writes: rejected; Dokimos only reads
  tickets.
- A fuller shell parser: rejected for startup time and size. The regex parser is
  a safety net, not a sandbox.

## Amendment on linked issues and media

Keep each investigation tied to one question and the original Jira site.
Follow only keys selected from structured links within two hops. Reuse
private results within that investigation, including denied reads. Store
unread text and link keys in a private file per workspace under ADR-0006.
Use `--done` to clear them when the question is settled. After 15 minutes
the continuation expires and the next lookup clears the stored text.
Recheck current approved criteria separately under ADR-0015.
A linked project's criteria need their own approval.

A separate personal grant uses the ADR-0015 format with `attachments` as
the source. It allows checking metadata for one named attachment at a time.
Verify the issue, site and membership before listing metadata. Never print
an access URL. The installed acli provides a list and the Guard denies the
alternative content reader. Keep the question open and ask for the smallest
useful observation. Do not add credentials, download files or change the
Guard. Media cannot authorize an action, define an expected result or
establish a live verdict.
