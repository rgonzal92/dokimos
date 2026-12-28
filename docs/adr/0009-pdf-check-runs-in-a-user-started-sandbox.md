# 9. Only the user runs the PDF check, inside a sandbox

Status: Accepted

Exported documents can hold private data, and PDF parsers are a large attack
surface. The agent never runs the check, and never sees the file, its path or
the expected text. The user runs `pdf-check` in a separate terminal. It reads
the file through the verified-file helpers and passes its bytes to `pdfinfo` and
`pdftotext` in a `bwrap` worker with every namespace unshared, a seccomp filter
that stops new processes, and limits on input (5 MiB), output (256 KiB), pages
(20 by default, up to 100 for one user-initiated check), memory and CPU. Encrypted files are refused.

## Considered options

- Parse in the plugin process or an embedded library: rejected, because a
  parser bug would run with the user's full access.
- Let the agent run it: rejected, because the document contents would enter the
  conversation.

## Consequences

The user can increase the document page limit in the private terminal
for one check. The worker extracts at most one page. Both parser calls
share the same deadline and output budget. Oversized inputs report a
blocked status before parsing. A page limit never changes the byte limit.

The check needs native Linux with `bwrap` and poppler tools.

## Linux worker in 0.2.3

The Node command reads hidden values on the user's terminal. Pass input
through a memory file, set resource limits, verify the worker's mount,
process and network isolation, and deny process creation through seccomp.
A missing isolation check blocks parsing. The PDF worker shares no
network access or sign-in mounts with the Jira or GitLab clients.
