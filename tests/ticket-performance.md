# Local ticket benchmark

From the checkout under test, use Node 24 with locked dependencies and local
Chromium or Chrome. Run these commands separately against the baseline and
candidate, with the same browser, machine and system load.

```sh
node tests/ticket-benchmark.ts 5 preview
node tests/ticket-benchmark.ts 5 single
node tests/ticket-benchmark.ts 5 summary
```

The first mode requests a preview before closing. The second goes straight
to finish after cleanup. The third also requests a concise JSON reply
on builds supporting `--summary-only`. The interrupted run stays open.
The driver counts report file renames and PNG reads in preview and finish
processes. Each graded browser journey has one image, so one PNG read and
one rename are expected per render. The blocked journey has no images.
For a focused repeat add a final argument of `read`, `form`, `defect`,
`blocked` or `interrupted`. Keep the same benchmark files on both checkouts
and record the revision alongside the JSON lines. Each line reports one
journey, the sample size and pairs of median and nearest-rank p95. At five
samples p95 is the maximum. Use at least 30 repetitions in alternating runs
before drawing performance conclusions.

Each repetition builds a fresh private home, a one-file Source Map, an
isolated ledger and a loopback fixture at revision `abc`. The ticket comes
from a local synthetic copy. The operator supplies the rule for the executable
cases. The unresolved case retains a proposal without authority. The driver
checks the required claim, selected case, verdict, finish and observation
counts, and stops on an unexpected response. The defect retries the exact
Finding delivery and requires the same ID. The interrupted case injects a
failed observation insert after the actual form submission, challenges the
replay lock and requires exactly one submission and a final began entry.

## Reading measurements

- All durations are wall-clock milliseconds. Total time starts before context
  and ends after the last command or refused replay. It excludes fixture setup,
  independent journal inspection and shutdown. Stage timings include launches
  and IPC. Browser method times sum every call of that method.
- CLI calls each launch Node. MCP uses a persistent child per active journey.
  The launcher's installation check is outside this experiment. Startup measures
  process time through static imports of the test meter. Load measures the
  command entry import. Later lazy imports contribute to their enclosing stage.
  Each child opens a separate ledger in the temporary home to instrument
  statements before loading the command. Its setup adds to wall time and
  falls outside the measured command SQL counts. Use the same meter revision
  on both checkouts to compare timings.
- Prepared statement counts and durations cover instrumented CLI and MCP
  processes. The begin-immediate duration includes lock acquisition. It cannot
  isolate pure contention. Iterator timing covers creation only. Separate
  reader worker counts and time include their startup and internal SQL.
  Refresh counts track writes of the map refresh stamp. Markdown renames
  count successful publications and time the rename operation. Full export
  overhead also includes rendering, proof reads, preservation and sync.
- Remote calls and waits count sandboxed Jira and GitLab launches. Both should
  be zero. CLI bytes count stdout, MCP bytes count response text. Retries
  include the Finding redelivery and replay challenge. Configured timeouts
  are safety limits and never enter the measured values.

Instrumentation is opt-in and confined to test subprocesses. Measurements
overlap, so adding them double-counts work. Keep outputs private. Scripted
runs do not use a model. Only separately authorized sessions with actual usage
records can establish tokens, guide readership or cost per resolved risk.

## Routine reading and follow-up calls

The three changed routine guides (test skill, test verification and run
report) measured 71,841 UTF-8 bytes together before the split at 0e498507.
After the split they total 59,025 bytes. This includes the new guidance
on scoped discovery. The report alone fell from 49,162 to 35,730 bytes.
Recheck with `wc -c skills/test/{SKILL,verification}.md skills/run/report.md`.
Include any conditional guides a task triggers in a real reading comparison.
For example, transition evidence adds 1,667 bytes.

The scripted five-journey suite does not read guides or request additional
Map Lookups. In read, form, defect, blocked and interrupted order, five
repetitions each gave median CLI counts of 6/6/8/5/3 for baseline preview
and 5/5/7/4/3 for single finish. MCP counts stayed at 4/4/4/0/4. The removed
preview explains the difference. These fixtures cannot establish any change
in model-initiated follow-ups or billed tokens.

## Offline Jira reads

On Linux with Node 24 and locked dependencies in both checkouts, run the
candidate's driver twice. Replace `../base` with the baseline checkout path.

```sh
node tests/jira-benchmark.ts ../base baseline
node tests/jira-benchmark.ts .
```

Each process uses a temporary private home, a synthetic attachment grant
and a fresh workspace ID per journey. The last argument selects the expected
baseline behavior for invalid identity and overlap. One warm-up per row
precedes 21 measured runs. These results compare c8fd0c52 → db667f75 on
Node 24.24.0. Counts are constant per run. Times are median / nearest-rank
p95 in milliseconds, rounded to two decimals.

| Journey | Commands | Runner calls | Reply bytes | Writes | Elapsed before → after | Lock before → after |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| Complete issue | 1 | 1 | 184 | 0 | 0.29/0.62 → 0.35/0.67 | 0 |
| Partial comments | 1 | 2 | 203 | 0 | 0.20/0.26 → 0.21/0.39 | 0 |
| Partial, invalid site | 1 | 2 → 1 | 135 | 0 | 0.05/0.10 → 0.07/0.13 | 0 |
| Ordinary pages after edit | 2 | 2 | 7298 | 0 | 1.68/2.27 → 1.97/2.30 | 0 |
| Saved pages and close | 3 | 1 | 7513 → 7519 | 4 | 1.56/1.74 → 2.42/2.93 | 1.20/1.35 → 1.50/1.87 |
| Denied link, retry and close | 4 | 2 | 461 → 464 | 6 → 5 | 0.84/1.00 → 1.59/1.86 | 0.38/0.46 → 0.82/0.98 |
| Overlapping questions and close | 3 → 4 | 1 → 2 | 376 → 630 | 3 → 6 | 11.14/11.28 → 12.54/12.94 | 10.79/10.90 → 1.18/1.42 |
| Attachment metadata | 1 | 2 | 236 | 0 | 0.14/0.20 → 0.12/0.15 | 0 |

Commands count in-process `ticket` invocations including refusals and
closure. Bytes sum UTF-8 answers and error messages. Runner calls count
simulated acli commands. No HTTP requests, model calls or live sign-in
occur. Timings include assertions, fixture replies and instrumentation,
excluding startup and home setup. Writes count successful regular-file
syncs. Lock time sums intervals from first observing a held lock in
`/proc/self/fdinfo` during a file status check through closing its descriptor.
This estimate misses acquisition and some initial work. The 250 ms lock
wait limit and 60 second read budget are limits, separate from the timings.

The overlap fixture starts the second question inside the first simulated
read and adds a 10 ms wait. The baseline refused all 21 second questions.
All 21 reached the runner before the first returned on the candidate.
Both cursors closed independently every time. See `ticket-workers.test.ts`
for separate processes, lost replies and cancellation. Neither build
retried a spent key, labeled an invalid site's rule approved or read
attachment content. Partial comments stayed visibly incomplete. A field
label in the display cannot establish a run verdict.

Ordinary paging mixed the old beginning with the new ending in every run.
Saved question pages preserved the original ending. These fixtures cannot
establish how often edits occur or justify a cache. Check current evidence
separately for grading. No live speed or cost conclusions follow.
