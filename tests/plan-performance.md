# Planning cost experiments

Run `node tests/plan-benchmark.ts 30` in the checkout with Node 24 and the
locked dependencies. This opt-in companion to the [ticket benchmark](ticket-performance.md)
uses private synthetic workspaces and an in-memory GitLab transport. It
alternates which implementation goes first. Columns are measurement, paired
round count, median and nearest-rank p95 in milliseconds. A failed reader,
missing route, mixed Generation or unequal output invalidates the run.

## Local measurements

Node 24.24.0 on Linux, 30 pairs per experiment, temporary storage and
concurrent local work. Each cell shows median / p95 in milliseconds.
These are operation costs. They exclude CLI startup, fixture setup and
the parity checks after each operation.

| Operation | Full save | Unchanged details skipped |
| --- | ---: | ---: |
| Draft | 0.608 / 0.903 | 0.283 / 0.390 |
| Draft export | 0.220 / 0.286 | 0.220 / 0.346 |
| Final | 0.553 / 0.925 | 0.280 / 0.346 |
| Final export | 0.203 / 0.467 | 0.198 / 0.281 |
| Linked start | 1.236 / 2.118 | 0.960 / 1.264 |
| Linked start export | 0.184 / 0.291 | 0.201 / 0.251 |

### CLI inventory readers

The CLI starts one reader, then launches pairs. Each worker has a 250 ms
deadline including startup and a 1 MiB limit in each direction. These
measurements include request validation, launches and decoding. They exclude
CLI startup, refresh and final inventory reconciliation. The 20 disjoint
route targets each reach one Page. For the overlapping workload 20 distinct
component names reach the same Page. The earlier route-only experiment
(1,300 / 1,386 versus 671 / 720 ms) used a different scheduler.

| 20 targets | Sequential ms | At most two ms | Sequential / paired reader peak KiB | Reply bytes |
| --- | ---: | ---: | ---: | ---: |
| Disjoint | 1,242 / 1,339 | 718 / 758 | 70,312 / 140,260 | 41,818 |
| Overlapping | 1,243 / 1,314 | 703 / 750 | 70,104 / 140,260 | 29,902 |

Each operation launches 20 workers. All 30 alternating pairs per workload
returned identical ordered replies including Generation, warnings,
omissions and target-specific evidence. No reader missed its deadline
in 2,400 timed launches. The memory probe runs separately before timing
and checks the launch count. For each batch it sums the high-water marks
reported by its workers and takes the largest such sum. This overestimates
simultaneous resident memory when peaks occur at different times or
pages are shared. It excludes the parent. Reply bytes count complete
worker JSON before combining results. This experiment uses a stable
Source Map with synthetic source files and no remote calls.

### Deployment reads

| Synthetic deployment consumers | Independent | Shared within purpose |
| --- | ---: | ---: |
| Goal | 0.071 / 0.127 | 0.056 / 0.101 |
| Start | 0.022 / 0.091 | 0.014 / 0.034 |

## Decisions

- Keep full Coverage Ledger saves. The test-only metadata update checks
  that every case, obligation and gap is unchanged before updating only the
  serialized plan with an exact previous-record check. This best case covers
  a notes-only edit, finalization and a linked run opening with 20 claims and
  20 cases. It excludes legacy migrations, contention and changed details.
  The regular save also rebuilds 41 detail rows. The start timing includes
  selection, run linking and journal insertion in one transaction. Both
  paths reopen the ledger independently after each commit, recover the
  expected plan and compare final detail rows and run links.
- Keep immediate Markdown exports. The saved-plan guide asks for a fresh
  readable copy. Plan commands reload the ledger, and a reader can regenerate
  the copy from those rows. Both paths render and atomically publish after
  each successful commit. Each export must match the reopened plan, including
  the new run link. Corresponding published files must agree byte for byte.
  The export rows bound the potential savings of skipping that work here.
  A real filesystem or a much larger plan could change the tradeoff.
- Use at most two simultaneous readers for multi-target CLI inventories.
  Both median and p95 fell on both workloads. The cost was roughly one
  additional reader in memory, within 2.1 times the serial reader peak
  on each workload. Larger graphs could cost more. The initial solo read
  lets a missing Source Map or verified Extraction Revision mismatch
  stop a command after one worker. A new command tries again. Plain
  Context Packets stop at the output limit, and single-target, MCP and
  run-start inference reads stay synchronous.
- The CLI tests in `context-replies.test.ts` and `plan-variants.test.ts`
  check interrupted workers, a changed Generation, out-of-order returns,
  replies over 1 MiB, a blocked reader, map loss during a pair, optional
  missing history, invalid targets and recovery after sync. A timeout or
  transient failure leaves other targets available. Cancellation and
  Generation conflicts return no partial success. The tests check that
  workers have exited when the CLI returns.
- Keep goal inference and run start independent. One configured deployment
  read uses two synthetic GitLab requests, one deployment and one merge
  request list. Goal inference can skip that read entirely. The experiment
  simulates two identical consumers **within** each purpose. Sharing one
  result reduces four requests to two per purpose with identical evidence.
  That extra consumer is hypothetical. No duplicate within-purpose request
  is established in normal use. In 15 pairs the revision changes between
  goal and start. Reuse across purposes would miss all 15 changes and
  would carry an old observation time even for unchanged revisions. The
  timings include local parsing and validation only. No network savings
  can be inferred.
