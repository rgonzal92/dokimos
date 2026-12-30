# 6. Keep approvals and private state outside the project folder

> The current owner-only receipts are workspace trust and the effects receipt. Older knowledge, counted-control and console grant files below are historical.

Status: Accepted

The agent runs as the user and edits the project folder freely, so nothing that
grants permission can live there. Sign-in profiles, the shared-browser registry
and the approval lists (`knowledge.allow`, `counted.allow`) live in personal
storage (`~/.local/share/dokimos`, mode 0700, links refused). Only the user adds
a digest to an approval list. The Guard asks before any edit to
`.dokimos/config.toml`, which holds the Standing Approval (ADR-0005).

Text that comes from tickets, pages or source crosses the same boundary in the
other direction. It reaches the agent only as Fenced Output, and nothing it says
can grant an approval: a Test Plan cannot approve its own changes, and a Shared
Browser passes no approvals to later clients (ADR-0002).

## Consequences

This limits honest mistakes and injected instructions. It does not stop code
running under the same account. Every new approval needs a file in personal
storage read through `core/files.ts`, never a project setting.

## Personal approval for individual effects

Use the same owner-only storage for `effects.allow`. Each digest covers
one effect within a particular workspace, run, case, build, deployment,
browser mode and declared change. A new target or changed scope needs a
new decision. In Shared Browser the digest also binds the Snapshot,
frame and row. The journal records the basis for each grant. A journal
entry alone never grants permission.

## Read-only Jira criteria

Setup may confirm a verified Jira site, project and criteria sources in
the Guard-protected `.dokimos/config.toml` (ADR-0015). This grants no action
authority. Personal approvals in `effects.allow`, `console.allow`,
`counted.allow` and `knowledge.allow` remain outside the Workspace.

## Amendment on personal workspace trust and structural safeguards (0.2.47)

Personal storage (`~/.local/share/dokimos`, mode 0700) now also stores
`workspaces.trust`, written atomically by the user-confirmed `dokimos trust`
command. Each line binds the resolved workspace path and the SHA-256 digest of
`.dokimos/config.toml`, read via a bounded regular-file check. Any edit to
`.dokimos/config.toml` invalidates prior trust until re-trusted.

Capabilities that rely on workspace configuration (`[policy].allow_writes` and
`[jira].allow_attachment_metadata`) require an active `workspaces.trust` entry;
cloned or modified settings never self-authorize. Structural counted controls
outside rows with a verified `data-testid` or `area` + `stable_selector` no
longer require per-control `counted.allow` digests, and exact-text
`[app].known_startup_errors` apply strictly during initial `goto` page load.
Existing `*.allow` files remain supported for backward compatibility.
