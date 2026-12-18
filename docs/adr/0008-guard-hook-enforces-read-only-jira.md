# 8. Enforce read-only Jira and safe shell use with a hook, not prompts

Status: Accepted

Skills say never to write to Jira, but a prompt rule alone can be ignored or
overridden by ticket text. A PreToolUse hook, the Guard, checks shell commands,
file edits and Jira or Atlassian MCP tools before they run. It denies Jira tools
other than get, search and list, allows only read `acli jira` commands, denies
`rm -rf` of home or root, and asks before force push, hard reset and edits to
the project settings. The Dokimos Jira client itself can only view a ticket or
check sign-in.

The Guard runs under system Python (`python3 -IS`) with a 5-second timeout,
outside the plugin environment, so it works before setup and cannot be changed
by installed packages. It must stay small and import little, because it runs
before every matched call.

## Considered options

- Jira REST or the Atlassian MCP server for writes: rejected; Dokimos only reads
  tickets.
- A fuller shell parser: rejected for startup time and size. The regex parser is
  a safety net, not a sandbox.
