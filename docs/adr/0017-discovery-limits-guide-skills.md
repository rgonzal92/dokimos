# 17. Discovery limits are workspace settings that guide the skills

Status: Accepted

Planning skills look for users of shared code within a fixed budget. A
workspace can change three of its limits under `[map]`: `discovery_lookups`,
`discovery_excerpts` and `discovery_excerpt_lines`. Dokimos checks their ranges
and names changed limits in the Context Packet footer. The skills follow the
footer. Dokimos does not count or stop an agent's reads.

## Amendment — inspect saved Pages first

Use the saved Page dossier before reading cited files. It can answer questions
about controls, constraints and requests without another sync. Verify an
Existing Test against the cited assertion before claiming automation coverage.

Default to 15 lookups (1–50) and 10 shared excerpts (1–30) of 200 lines
each (10–500). The previous defaults left only two 40-line application
excerpts after checking a test. Existing explicit settings still apply.

## Considered options

- Enforce the limits in code: Dokimos cannot see the reads an agent makes with
  its own tools, so the limits would look stronger than they are.
- Keep fixed limits: a helper used on many Pages then always leaves a Gap.

## Consequences

Settings reject unknown names, so removing or renaming one of these breaks
saved workspaces. The other discovery limits stay fixed. A plan still reports
the exact number of consumers it did not check.
