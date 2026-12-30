# Optional settings and personal approvals

## General QA Requirements

In the approval turn offer four optional General QA Requirements separately. Keep each off
pending personal review. Offer `Render` for usable content when ready, `Interact` for ordinary
actions without crashes, `Persist` for a confirmed save surviving reopening and `Withhold` for
no raw exceptions on user-facing screens. For each requested proposal follow General QA
Requirements and Personal review in `${CLAUDE_PLUGIN_ROOT}/docs/knowledge.md`. Show
application, included and excluded Pages, role, build, Prerequisites and checkpoint before
review. Workspace trust enables reviewed requirements; no rule permits a Live Effect.

## Slow staging

Omit `settle_timeout_seconds` and `wait_timeout_seconds` in `[browser]` unless staging is slow.
When runs keep stopping on `incomplete_requests`, `graphql_incomplete` or wait timeouts that
finish moments later, propose the lowest value that covers them (2 to 30 and 4 to 15). They
apply after `browser_reset`, or after release for a Shared Browser.

## Background requests

GraphQL subscriptions and listed operations stay exempt even in required checks.
For recognized polls Dokimos can skip waiting and count unfinished requests separately.
Observed failures and unreadable replies still need review. Required GraphQL checks
also wait for these polls. When a report stops on `graphql_incomplete` and its diagnostics
name a poll or telemetry operation, ask the user whether that operation can ever decide a
test. Only then propose its name for `background_operations` in `[app]`, with at most one `*`,
such as `Track*`. A listed operation never blocks, even when it fails, so never list one that
saves or loads tested data. For other
addresses propose `ignore_noise` with a path such as `/health/*` or a host such as
`telemetry.example.test/**`.

## Console errors

For recurring page-load console errors, list exact startup messages under
`known_startup_errors` in `[app]` and confirm workspace trust per
`${CLAUDE_PLUGIN_ROOT}/skills/run/reviews.md`. Only if the user wants full
console error text for personal inspection, set `keep_raw_console = true` in
`[browser]`. Dokimos saves it privately in `.dokimos/runs/<run>/console-raw.jsonl`
(mode 0600, human-only).

## Counted Controls

Buttons with changing counts (such as `"3 Pending"`) reuse cached locators only
when backed by a stable structural ID (`data-testid` or `#id` with an area)
outside list rows. No allowlist or config entry is needed; otherwise click from
a fresh Snapshot Ref without `save_as`.

## Private data in screenshots

Dokimos covers password and card fields and any element marked `data-pii`. Ask the user which other
places show personal data, such as a customer name or account number. Propose their simple CSS
selectors for `mask_selectors` in `[browser]`, for example `[".customer-name", "[data-testid=\"ssn\"]"]`.
Covered text cannot support a visual check. The selectors do not change the text of a Snapshot.

## Start Check

Offer this when the application shows the signed-in account, role or visible context as plain text on one page.
Dokimos then verifies them at the start of every run without a separate round. Ask which page shows
them. Find each label's element in a Snapshot and in source, and propose one simple CSS selector with
its exact visible text. Each selector must match one visible element outside any input or frame.

`[start_check]`
`path = "/home"`
`account = ["[data-testid=\"account\"]", "Sandbox"]`
`role = ["#role", "Reviewer"]`
`[start_check.context_markers]`
`environment = ["#env", "Sandbox"]`

Use distinct elements, never a personal name. A label holds plain letters,
digits, spaces and `. : / _ -`. Dokimos refuses one that looks private, such as
six digits in a row or the word "secret". Omit `path` to use `base_url`. A run
can name another role or context marker, never another account. This check
grants no approval.
