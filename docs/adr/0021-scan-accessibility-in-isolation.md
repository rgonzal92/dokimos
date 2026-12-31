# 21. Scan accessibility in an isolated browser context

> Current scoped scans pin the selected DOM root and return bounded observations. Whole-document visual state comparison was retired.

Status: Accepted for the first automated checks (#446)

Use a pinned local copy of axe-core 4.14.1. Execute verified source in a
Chromium isolated world after a requested state has settled. Disable preloading,
automatic frame traversal and frame messaging. Replacing the default messenger
removes its message listener. Return only bounded rule summaries to Dokimos.
Treat missing or altered code, timeouts and unavailable scopes as incomplete.

Run button-name, label, image-alt and color-contrast by default. A scan
can also request a rule from the installed axe inventory. Validate its
ID and pin the live DOM root for a scoped scan. These checks cover a
subset of automated WCAG A and AA checks. A clean result describes only those
rules in the examined state. Keep manual review, keyboard and screen reader
tasks visible.

Scan permitted frames explicitly. In the trial the nested same-origin document
could be scanned independently. A sandboxed opaque document was absent from
the top-level DevTools frame tree but present in Playwright. Check the intended
scope against the live browser frame inventory and report gaps for skipped
documents. The isolated world worked with script-src 'none' on our fixture.
Other blocked environments must fail visibly.

## Asset decision

Use the official npm distribution. Keep the copyright header on axe.min.js,
the MPL 2.0 LICENSE and LICENSE-3RD-PARTY.txt together. Reference the
corresponding source in the bundled NOTICE.md.
Include the scanner and notices in install checks and the build fingerprint
(ADR 0010). The original inventory excluded JavaScript and plain text.
Verify scanner bytes against the pin before execution, even after startup.
The trial checked an offline copy, a missing file and a modified file.
Verify the final distribution independently during packaging.

The scanner is 653,780 bytes and the notices total 19,687 bytes. No new
runtime is needed. Run `npm test -- tests/browser-passive-monitor.test.ts` with the locked packages and local Chromium.

## Original trial

On e27b0d7, ten consecutive visible UI Checks used the same Snapshot Ref
before and during scanning. The Shared Browser used the in-process headless
Owner fixture. Both hosts preserved focus, input value, DOM, scroll position,
the page's axe global and the isolated world's window listener count.
The delayed dialog exposed an unnamed button. The private field triggered
a label violation without putting the value in the evidence.

| Host | Baseline p50 / p95 (ms) | With scan p50 / p95 (ms) |
| --- | --- | --- |
| Local | 6.5 / 9.3 | 37.0 / 51.2 |
| Shared Browser | 6.8 / 9.7 | 35.2 / 44.4 |

Both modes issued zero requests after page setup. Additional evidence per
check went from zero to 145 JSON bytes. Timings include instrumentation
and use nearest-rank p95. These small samples set no performance threshold.

## TypeScript scanner (0.2.2)

Load the locked axe-core 4.14.1 script after verifying SHA-256 digests
for the script, notice and licenses. Run the default rules and any additional requested rule in
the isolated world with messaging disabled. A failed page check, changed
document or incomplete frame inventory leaves a Gap. Save only verified
results linked to the triggering case.

## Stability Checks in 0.2.7

Request stability on an individual batch under a personally reviewed General
QA Render or Interact expectation. The flag grants no action permission and
adds no MCP tool or argument. Keep navigation, API checks, grouped checks
and accessibility scans separate.

Use Chromium's PerformanceObserver in isolated worlds for the current
document and its same-origin descendants. Compare the DevTools inventory
with Playwright's live frames. Record omitted opaque or cross-origin frames
as a Gap. Reject changed documents and incomplete measurements. Disconnect
after the action and two animation frames. A separate timeout bounds cleanup.

Sum layout-shift scores only where Chromium reports no recent input. This
action window differs from a whole visit's web performance score. Keep up
to three distinct hints drawn from a closed list of standard roles and
tags. Count long tasks of at least 200 ms from the main frame once, including
work attributed to same-origin children. Keep only totals, the longest
duration and bounded Gap reasons. Never return node IDs, attributes, page
content, form values or a raw timeline. Apply the grading rules in ADR 0016.

### Start measurement after verification

Preparing a reader used to include movement and long tasks from checking
readiness. Either could fail a step that did nothing. Watch for navigation
and frame changes throughout setup and execution. Prepare the isolated
readers once, then open each window after the final readiness check and
before the guarded step. Use that frame's own clock to exclude earlier
entries even if Chromium delivers them late. Keep the dispatch checks,
settling period and two animation frames inside the window.

Require every permitted frame to confirm that measurement started before
sending a recorded click, fill, selection, key press or hover. If setup or
confirmation fails or times out, keep the claimed batch, record the Gap and
mark the step unsent with zero completed steps (ADR 0016). A check or wait
can still run once and retain the Gap. A failure after dispatch cannot
establish that the step was unsent. Never repeat a step to replace missing
evidence. Bound each phase and disconnect the readers on interruption,
with an expiry in the page if the connection is lost.

### Visible browser benchmark

On Linux with Node 24.19.0 and Chromium 159.0.8154.112, run
`DOKIMOS_BENCHMARK=1 node_modules/.bin/vitest run tests/browser-stability-hosts.test.ts --reporter=verbose --silent=false`.
Each host ran 12 alternating pairs of baseline and measured checks against
the same Snapshot Ref. The Shared Browser used its detached owner. A separate
warm-up first verified a real layout shift and a 640 ms blocking task and
checked that the same Ref still worked.

| Host | Mode | Action ms p50 / p95 | Reply bytes p50 / p95 | Stability field bytes p50 / p95 |
| --- | --- | --- | --- | --- |
| Local | Baseline | 88.42 / 96.57 | 366 / 366 | 0 / 0 |
| Local | Measured | 92.00 / 106.21 | 366 / 366 | 101 / 101 |
| Shared Browser | Baseline | 91.23 / 97.84 | 366 / 366 | 0 / 0 |
| Shared Browser | Measured | 91.08 / 93.48 | 366 / 366 | 101 / 101 |

Timings cover browser execution and journal writes. Issuing the batch and
reading the saved result fall outside the timer. Bytes count the serialized
browser reply and the contribution of the stability field to the observation.
Use nearest rank. With 12 observations p95 is the maximum. These numbers
describe this fixture only. Measured batches skip Playwright Draft capture,
so the comparison includes both changes. Both hosts preserved browser state
and issued zero requests after page setup. Discovery still returns four
tool definitions totaling 1,887 UTF-8 bytes.
