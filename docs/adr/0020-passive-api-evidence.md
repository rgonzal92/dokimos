# 20. Verify API status without reading response bodies

Status: Accepted

## Decision

Limit passive API checks to response metadata. Bind one expected first-party
fetch or XHR to the selected action, Page, record and attempt. Require a
unique request matching the approved origin, method and route. Bind
path parameters in declaration order. Accept a relative path or an
approved absolute URL. Compare the origin and path independently of
query parameters. Verify the
declared 2xx, 4xx or 5xx status, including an expected rejection. Track the
request from its start through completion. Treat duplicate, redirected,
failed, pre-existing, late and interrupted requests as gaps. Close observation
on cancellation and reset. Never retry the action or refetch a response.

Timing alone cannot distinguish an identical background poll from a request
caused by the action. Where that distinction matters, require independent
evidence of attribution or record a gap. Do not infer persistence from a
successful status. Store only bounded redacted metadata with the run.

## Evidence

The original trial used a disposable
loopback order service, the local host and the in-process Shared Browser
owner. It alternates ordinary clicks with clicks observed by a temporary
request listener. It measures the listener, excluding journal writes.
The existing Passive Monitor remains active throughout.

On 2026-12-25 at the 0.1.118 baseline, each mode sent exactly 20 requests
for 20 clicks. The table gives the incremental encoded status payload and
nearest-rank click times in milliseconds. These samples impose no timing gate.

| Host | Listener | Bytes per click | Median | p95 |
| --- | --- | ---: | ---: | ---: |
| Local | Off | 0 | 133.3 | 133.8 |
| Local | On | 14 | 133.4 | 134.3 |
| Shared | Off | 0 | 133.3 | 134.1 |
| Shared | On | 14 | 133.6 | 134.0 |

A gzip response smaller than 4 KiB expanded to 1,048,578 bytes. A chunked
response of the same decoded size gave no upfront length. Malformed JSON
also returned HTTP 200. Only the synthetic application consumed the bodies.
The installed Playwright response readers return the complete body and offer
no decoded-byte ceiling. A check after loading the body would come too late.

## Consequences

Report unsupported value checks explicitly. Keep existing GraphQL diagnostics
separate from operation-specific proof. Before enabling body checks or
independent readback, demonstrate a hard decoded-byte limit before buffering,
as well as authorization, identity and freshness for any additional read.
The trial establishes none of those independent read guarantees.

Estimate 300–500 production lines for passive status matching and explicit
body limitations, excluding common plan and report integration. The trial
adds no production code. Revisit this estimate if a bounded reader becomes
available.

## Release verification (#452)

The original combined workflow compared the following journeys. Each host
alternates ten ordinary journeys and ten with both checks enabled in one
browser. Each journey sends one synthetic PATCH. A final missing-dialog
journey runs separately. The application returns HTTP 200 with an incorrect
draft value. The response status matches, the unnamed button fails the
required rule, and a missing dialog blocks credit. Replay runs offline.
The installation tests remove each scanner asset in a temporary copy
and verify that Dokimos refuses to load the incomplete scanner.

Compare enabled and disabled median and nearest-rank p95 milliseconds by
action. Unlike the exploratory trials here and in ADR 0021, these timings
include screenshot capture and journal writes. Bytes measure only the
encoded result object. Any extra request or local launch fails the check.

Budget an estimated 450–750 production lines for approved templates,
session and record binding, freshness checks and reporting if a suitable
transport exists. This excludes building a new transport. The passive
workflow provides no guarantee that a new read can be made exactly once
under the right account. Keep that work disabled until both are proven.
