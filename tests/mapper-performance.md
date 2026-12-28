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
