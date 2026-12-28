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

| Operation | Sequential | Two concurrent |
| --- | ---: | ---: |
| 20 map targets | 1,300 / 1,386 | 671 / 720 |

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
- Investigate two readers at a time on larger installations before changing
  the default. Each round queries 20 distinct routes on one saved map.
  The paired variant uses the same isolated graph reader, ledger, 250 ms
  deadline per target and 1 MiB reply limit. It overlaps pairs of child
  processes and preserves input order. The script compares complete replies
  including omissions and warnings. It exercises a stable Generation with
  no forced timeouts or concurrent refresh. The shorter elapsed time costs
  concurrent processes and does not remove any of the 20 launches.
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
