# Mapper and browser measurements

Use Node 24 with locked dependencies and an available display. Run from the
checkout root. These commands use a loopback app, temporary profiles and the
local MCP server. They make no model calls.

```sh
node tests/mapper-benchmark.ts 30
DOKIMOS_COMPACT=1 node tests/mapper-benchmark.ts 30
node tests/mapper-benchmark.ts 30 stress
node tests/mapper-benchmark.ts 1 tasks
DOKIMOS_COMPACT=1 node tests/mapper-benchmark.ts 1 tasks
```

The first two commands use the same fixtures in headless and Shared Browser
modes. Each starts with a cold discovery and save, warms every path, then
rotates the order using a fixed pseudo-random seed. The server must receive
one intended request per click. Arrays give p50, p95 and p99, in order.
With 30 observations p99 is the largest sample. Count all MCP result text,
including discovery and embedded Snapshots. Elapsed time includes stdio.
The large fixture includes a frame and records. Its timed click targets
the main page. Browser regression tests cover interactions inside frames
and dialogs.

`stress` adds 15,000 names and runs a separate indexing process against
the same map while the browser clicks. It checks the final hit count.
`tasks` runs one deterministic pass per browser mode with a five-field
submission, a filtered 100-row list and a renamed button. The app records
which action happened. The last task must refuse the changed name before
a second click and rediscover the control. A script cannot measure agent
decisions, billed tokens or task completion by a model.

## Local observations during 0.2.22 development

Node 24.24.0, locked Playwright and SQLite, virtual display. Thirty samples
per row after warm-up. These are observations from development builds,
before the final error fallback and hint wording changes. Compare identical
saved-name clicks. Times include a loopback request.

| Default browser, 61 buttons | Median ms | p95 ms | p99 ms | Median bytes |
| --- | ---: | ---: | ---: | ---: |
| 0.2.21, full | 234.8 | 250.0 | 250.1 | 1,785 |
| 0.2.21, suppressed | 231.8 | 244.3 | 247.4 | 276 |
| Candidate, full | 233.8 | 238.5 | 239.2 | 1,735 |
| Candidate, suppressed | 230.3 | 233.7 | 246.2 | 227 |
| Candidate, automatic | 233.3 | 235.2 | 235.7 | 347 |

Automatic replies still paid for a validated view. On the page with 1,500
table cells, automatic and full replies both returned 3,219 bytes. In the
scripted tasks, form submission benefited most. The table kept its complete
bounded view. The five-field recorded test also needed four extra Cursor
reads with sequential Refs versus zero with a batch or Intent Locators.

### Where time went

Separate temporary probes timed function boundaries and counted SQLite
statements and accessibility reads. Timings overlap. Do not sum parent and
child durations or treat Playwright calls as protocol message counts.

- With a saved name and full output in 0.2.21, median settling was 121 ms
  including request completion and quiet time. The UI step took 91 ms,
  including 45 ms of pre-click checks (34 ms scrolling). Initial readiness
  took 8 ms, build comparison 6 ms and the final Snapshot 4 ms. These
  components explain most of the observed 236 ms in the instrumented host.
  A separate idle probe fell from 60 to 50 ms with the same quiet threshold.
- Suppressing output saved one full accessibility capture on the small page
  (2.5 ms median) and the large page (42 ms). The simple explicit and
  saved-name clicks needed no extra trees. Ref clicks still performed two
  validation reads, about 83 ms together on the large page with output off.
  Discovery was a separate call. Retain those checks for moving records.
- For the same saved-name click the instrumented candidate settled in
  114 ms and dispatched the click itself in 33 ms. With full output,
  application write transactions dropped from six to one. SQL SELECTs
  rose from 30 to 31 as learning rechecked ownership. With output off
  writes fell from five to one and SELECTs rose from 26 to 27.
- With 5,000 names the median hints query fell from 5.4 to 0.9 ms. At
  15,000 names the previous query failed all 31 trials. The bounded query
  passed all 31 with a median of 2.7 ms. A two-step burst produced a single
  learning commit.

### Storage decision

Thirty concurrent browser actions completed with their expected hit counts.
For 105 synthetic files the median unchanged refresh was 120 ms, one file
126 ms, component 126 ms, Page Object dependency 128 ms and full refresh
129 ms. The respective parse counts were 0, 1, 2, 3 and 105. In a separate
instrumented run, each of the two isolated Ledger reads took about 47 ms
on unchanged inputs. Linking, saving graph relationships and reconciling
seeds each took under 1 ms. The test-derived control survived refresh.

Keep Format 3, shared identities, the separate Ledger and isolated readers.
These fixtures give little reason to add a cross-call cache, change the
schema or remove source hints. Before reworking storage, measure larger
repositories and whether both Ledger reads can safely share isolation
without losing freshness. Retain the tests for historical coverage after
interruption and withdrawal of stale declarations.

## Ticket preparation and form entry (#620)

Run both comparisons on the same Node 24 checkout with a local browser.

```sh
DOKIMOS_COMPACT=0 node tests/ticket-benchmark.ts 5 single form
DOKIMOS_COMPACT=1 node tests/ticket-benchmark.ts 5 single form
DOKIMOS_COMPACT=0 node tests/mapper-benchmark.ts 5 checkout
DOKIMOS_COMPACT=1 node tests/mapper-benchmark.ts 5 checkout
```

With #608–#612 and #614–#616 on 0.2.22, the recorded form passed
five times per setting with exactly one submission per run. Both used
five CLI calls and four browser calls including readiness and two resets.
Both returned a median 1,260 bytes of MCP result text with zero follow-up
Snapshots. The action requested a screenshot, which keeps the full view.
Median/p95 total times were 3,284/3,306 ms for full replies and 3,152/3,296 ms
for automatic replies. This includes plan and report work.

The separate checkout probe measures browser calls without a journal or
screenshot. Each sample starts a fresh MCP host and dedicated profile.
It checks readiness, resets, navigates and fills a search box. A loopback
request with a 120 ms server delay reveals the autocomplete option and
a validation message. Selecting the option must show readiness. Only the
five independent fields can be batched. Each submission requires a fresh
control check and exactly one correct server hit. Both variants keep
ordinary per-step settling and the final reset. Order alternates each round.

| Replies and field entry | Calls | Cursor reads | Bytes | Ready ms | Lookup ms | Cleanup ms | Total ms (median/p95) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Full, sequential | 12 | 0 | 14,501 | 646 | 238 | 30 | 1,929/1,969 |
| Full, batch | 8 | 0 | 8,211 | 629 | 234 | 30 | 2,022/2,101 |
| Automatic, sequential | 16 | 4 | 12,234 | 620 | 239 | 31 | 1,946/1,992 |
| Automatic, batch | 8 | 0 | 5,736 | 619 | 235 | 30 | 2,041/2,119 |

Values are medians unless indicated. Each row has five observations, so
nearest-rank p95 is the maximum. Calls include Cursor reads, the only
follow-up Snapshots in this probe. Bytes include all MCP result text.
Ready includes the Info-only Check and initial reset. Lookup includes the
fill and wait for the delayed reply. The two settings ran separately under
variable local load. Fewer calls and bytes did not yield faster median
completion here. These small samples cannot establish staging performance
or model usage.

Keep full replies by default and retain separate readiness and reset calls.
The run must start between them before opening the browser. A managed-tab
swap can leave saved authentication intact. Keep identity and permission
checks in place on every run. Batch only independently verified inputs.
Preserve the stop on expired authentication and protect unrelated shared
tabs. Run the browser host lifecycle, MCP, approval, picture and recorded
rounds suites alongside this probe for shared ownership, failed actions,
masked pixels and interrupted replay protection. A rollout still needs the
separate model comparison and safety checks.
