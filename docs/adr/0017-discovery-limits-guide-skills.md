# 17. Discovery limits are workspace settings that guide the skills

> Current guides use evidence needs and returned limits or cursors. Earlier per-guide excerpt budgets are historical guidance.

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

## Amendment — scoped follow-up Map Lookups

A seeded ticket has one plan ID across follow-up lookups. The optional
`plan_id` on `map_query` groups those calls on this MCP connection. Count
every dispatched lookup, including failed requests and continuations, UTF-8
evidence bytes before adding the meter, and time spent in the lookup. Respect
the configured lookup count and stop at 30,000 bytes or 60 seconds. Withhold
a result that crosses the byte or time limit. Keep each lookup's own deadline.
Limit tracking to 256 plans per connection and refuse new scopes when full.

The count is partial. It cannot cover previous connections, CLI calls, direct
reads, searches or work in another tool. The skills retain the shared budget,
including those operations, and must stop earlier if any limit is exhausted.
Leave standalone unscoped lookups unchanged. Keep the four tools under the
existing combined definition budget.

## Amendment — non-withholding discovery budget notices (0.2.47)

Scoped follow-up `map_query` calls no longer hard-block pre-query or withhold
read-only search results when the configured lookup count, 30,000-byte budget,
or 60-second budget is crossed. Instead, every reply remains bounded and
paginatable, prints the cumulative cost meter, and appends a visible
`Notice: Discovery budget reached` once the soft threshold is crossed so the
agent can finish essential verification or stop cleanly. A generous runaway-loop
safety cap (`max(limit * 4, 60)` calls, 240,000 bytes, or 240,000 ms) remains
enforced in code.
