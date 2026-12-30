# 1. Keep browser state in the plugin connection

> The connection still owns browser state. Run receipts bind actions to append-only journal entries. Static source lookup is separate from browser control.

Status: Accepted

## Context

Testing one page can require several actions across a dialog and nested frames.
Reopening the page loses that state. Source indexing and ticket reads need to
work even when a browser is unavailable.

## Decision

Claude Code starts `dokimos mcp` over standard input and output. It keeps one
browser session for `browser_act`, `browser_snapshot` and `browser_reset`.
Closing the connection closes the session. This removes the need for a separate
socket service. ADR-0002 adds an opt-in exception on native Linux.

Direct commands read tickets, map code and store findings. They share a local
SQLite database with the browser. A human signs in through the installed
browser. Passive listeners let the browser handle redirects, cookies and network
requests without a proxy.

One agent uses the source map to plan checks and evaluates observed results
against acceptance criteria. A static JSX prediction cannot establish what the
user actually saw. Each pass or failure needs a screenshot and an error summary.

## Consequences

Intent Locators reduce repeated page inspection. Dynamic references may still
require a scoped snapshot or a targeted source read. The application workspace
owns configuration and evidence. Keep these private. Any feedback sent to the
plugin builder requires manual review and redaction.

## Amendment (2026-12-17)

`dokimos mcp` also exposes one strictly read-only `map_query` tool (`find`,
`trace`, `impact`, `unresolved`, `context`) over the existing stdio connection
so warm lookup queries avoid repeated launcher startup.
`map_query` reads saved map data through an isolated process with a deadline,
never mutates the saved Source Map, and never launches
Playwright (which remains lazy until a `browser_*` call arrives). For routes,
symbols and relative or repository-qualified file paths, `context` renders the
same Context Packet as the offline command `context --no-sync`. It never syncs,
starts Git or contacts Jira. Ticket and diff requests stay on the CLI.

## Amendment: passive observation

The browser is observed, never intercepted. The Passive Monitor listens to
browser events and never routes or changes requests. After an action, the
browser waits for a short quiet period on those events, up to the configured
settling limit. Each batch reports
its unfinished REST fetch and XHR requests as `incomplete_requests` and REST
transport failures as `http_failed`, excluding normal browser cancellations.
GraphQL keeps its own incomplete counts and reasons. Late REST transport
failures, HTTP 5xx and first-party HTTP 4xx count as `unassigned_http` outside
the next case. At handoff, a Shared Browser reports all pending requests once in
prior activity, including GraphQL.

The monitor dismisses alerts, confirmations, prompts and beforeunload dialogs
without reading their text. It records only the kind and a `dialog` count so the
batch can continue and capture a screenshot. These four optional counters appear
only when positive. Unverified pending requests, unexplained failures and
unexpected dialogs block PASS.

With the `map_query` amendment above, the connection serves four tools:
`browser_act`, `browser_snapshot`, `browser_reset` and `map_query`.

## Amendment on UI Checks

A read-only `check` step in `browser_act` can verify a live state without
returning a Snapshot. For example,
`{"op":"check","target":"testid:save","value":"disabled"}` checks the Save
control. Use a readiness marker before testing absence. Text checks compare
short, non-sensitive rendered text outside fields. The reply omits both expected
and actual text. Failure stops the batch and triggers its usual screenshot. A
passing batch needs `screenshot=true` for Case Evidence. Both paths keep the
Passive Monitor counts. When a tree is needed, `snapshot=true` accepts the same
`find` and `scope` as `browser_snapshot`.

## Amendment on frame startup

During a batch the monitor waits for allowed child documents and their
load event within the settling deadline. An async script can start a query
after DOMContentLoaded. Ending observation there
can leave that query unassigned during the next Snapshot. Waiting for load
also includes slow frame resources in the same deadline. An
unfinished load, even during screenshot capture, records
`frame_load_incomplete` and blocks that attempt. A history update without
a document request leaves the current frame ready.

An observed first-party document starts a loading interval for the main
page or a child, even when its address is ignored for diagnostics. Foreign
frames and history updates cannot start one. The interval ends when the page
goes quiet, the wait expires or the batch records its evidence. A late
completion or redirect cannot reopen it. Mark each assigned
GraphQL request when it starts. Only a checked reply from one of those
startup requests adds to `graphql_during_load`. A `goto`-only batch cannot
satisfy `graphql_required` with startup traffic. Verify the intended operation
independently. Requests started outside the batch stay unassigned.

Count each complete GraphQL reply once. A single request, including a bare
GET or a named persisted operation, needs a single result. A batch needs an
array with one result per request, even for a one-item batch. An invalid or
unsupported request or reply stays incomplete. Keep known errors and filtered
messages from inspectable partial replies without giving checked credit.
Parse the request once and retain only its shape, startup classification and
safe operation labels for response checks and diagnostics. A reply completed
before collection can count after a wait expires. Later replies cannot change
the collected evidence or earn credit in a new batch.

## Amendment on original browser screenshots

The 0.2.18 amendment covers private fields. The rest of this section applies.

Keep the original viewport PNG on successful checks and automatic failure
captures. A tester can compare what appeared in a field with the surrounding
page. The browser controls how password fields render. Every visible value
can appear in the image. Keep the existing private storage, sign-in stops,
Field State restrictions and separate protections for text output. A
persistence check still needs the same control verified on return.

## TypeScript browser (0.2.2)

Use playwright-core 1.66.1 to drive installed Chrome over its private
pipe. Load the library only when the user needs a browser. A status
check without a page and a Source Map query can run without Chrome.
Keep request monitoring passive. Never intercept a request, perform
independent API reads, expose a debugging port or record trace archives.
If a requested check fails, retain the private viewport image when the
session and location are still safe. Withhold credit for obscured proof.

## Amendment on relevant requests (0.2.16)

Every fetch that started during a batch used to count against it. A poll, a
telemetry call or a query slower than two seconds then left an incomplete count
that nothing could clear. Settling now waits up to ten seconds by default for
the requests that matter, and once for each request that stays stuck. A quiet
page still returns after 50 milliseconds.

Subscriptions and operations listed in `[app] background_operations`,
including listed mutations, stay exempt even in a required batch. They get
neither checked nor startup credit. Failures and unfinished work have
`background_` counts. A mixed batch remains subject to checks unless every
operation is exempt.

After a page sends the same query or REST `GET` on its own at least twice,
the monitor can skip waiting for that poll and count unfinished work as
`background_incomplete`. Observed HTTP failures, GraphQL errors and unreadable
replies still count against the case.

A request counts as sent on its own when no gesture is in progress and it starts
at least one second after the last gesture and after the last request tied to a
gesture. Every other request is tied to the gesture and always counts, even when
it looks exactly like a known poll, because an application often refetches the
polled list after a save. Two requests match on their operation, text and
variables. Current times, page cursors and trace IDs are ignored. Two requests
at the same delay after separate gestures count once, because a timer can start
a refetch.

Counting repeats alone was rejected for the same reason. Mutations and
operations of unknown kind, such as persisted queries sent without their text,
count unless they are listed. A batch with `graphql_required` disables the
automatic poll exemption. Bodies are compared in memory and never saved.

A poll that starts within a second of a gesture can still block when it never
finishes. So can polls beside a long-polling request that is always open. List
the operation or add the address to `ignore_noise`.

## Amendment on dialogs, tabs and pictures (0.2.18)

Dismissing every dialog made delete and discard flows untestable. A step can now
name the answer it expects with `dialog`. One rule answers one dialog, and
`accept=<text>` requires the message to contain that text. The rule applies only
from the moment the gesture is sent. Dokimos first waits until the control is
visible, enabled, still and uncovered in every frame around it, so a dialog from
an earlier step cannot take the answer. For a click the rule applies only once the page receives the
press on that control. Dokimos looks at the page for these checks. A Playwright trial click was
rejected, because it sends mouse events that the page can see. Everything else is
still dismissed, also inside a tab the page opened. Dokimos records each message with secrets, addresses and long
numbers masked, so the report shows what was accepted. Approval stays with
ADR 0005. Read-only rules cannot accept a dialog.

One extra tab used to stop the browser until a reset. The browser reports a tab
opened by the page together with its opener. Dokimos lets it load for up to three
seconds, takes a private picture, records its route and closes it. It records a
tab on another address and closes it too, but the request has already been sent,
because traffic is never intercepted. A tab without an opener belongs to a person,
so Dokimos never closes it and stops instead. The same holds for any new tab
between calls in a visible browser, where a person may have clicked the link.

Screenshots no longer keep every visible value. Dokimos covers password and card
fields, `data-pii` and the selectors in `mask_selectors`, in every frame. It
waits up to a second for that content to stop moving, takes the picture into
memory, measures again and paints the areas into the image. Only the painted
image is written to disk. Content that keeps moving is covered along its whole
path with a margin. If it jumped too far or a frame changed, the picture is
discarded. Two further attempts cover every frame whole. After that no picture
is kept. A frame that fails or does not answer within 0.3 seconds is covered
whole.

Playwright's own `mask` option was tried first. It covers the boxes of elements,
but private text can lie outside its element, for example under
`display: contents` or a tight line height. Covering an ancestor instead hid most
of some pages. Measuring each line of text and cutting it at the edges that hide
it avoids both. Closed shadow roots in the page itself, canvas content and text
that a style rule adds outside its element stay out of reach.

A stop used to leave no trace of its cause. Dokimos now tries for 1.5 seconds to
save one picture with every form field covered. It has its own field, never
counts as evidence and is meant for the user.

## Frame approval for gestures

A Snapshot can describe an embedded application before it is approved.
Check the target and its enclosing frames against the application hosts
before admitting a batch, including pointer actions, scoped scripts and
scrolls. Refuse sign-in destinations and opaque origins. An embedded local
document can use its inherited approved origin. Check again at dispatch
because a frame can change or a control can appear during the batch.
Preserve completed actions and the usual replay protections on a later stop.
