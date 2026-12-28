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
