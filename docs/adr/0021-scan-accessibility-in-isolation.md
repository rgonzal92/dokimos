# 21. Scan accessibility in an isolated browser context

Status: Accepted for the first automated checks (#446)

Use a pinned local copy of axe-core 4.14.1. Execute verified source in a
Chromium isolated world after a requested state has settled. Disable preloading,
automatic frame traversal and frame messaging. Replacing the default messenger
removes its message listener. Return only bounded rule summaries to Dokimos.
Treat missing or altered code, timeouts and unavailable scopes as incomplete.

Start with button-name, label, image-alt and color-contrast. These cover a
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
runtime is needed. Estimate 550–800 production Python lines for packaging,
validation, frame handling, bounded evidence and browser integration. Recheck
the estimate after the first advisory scan.

## Reproduce the trial

From the checkout, after the usual locked setup, fetch the pinned release once.
The final command can run offline with local Chromium and the unpacked package.

```sh
trial=$(mktemp -d)
(
  cd "$trial" || exit 1
  npm pack --ignore-scripts axe-core@4.14.1
  digest=$(openssl dgst -sha512 -binary axe-core-4.14.1.tgz | openssl base64 -A)
  test "$digest" = 'FHfa+lmNjQZfJz1q8wKqIDwC6DExcHt/pkjNQb09a3NPjCKg2rhu5qb2S4r76ASyFNNtuFooJpZe37OgudVGtQ==' || exit 1
  tar -xzf axe-core-4.14.1.tgz
) && AXE_PACKAGE="$trial/package" uv run --no-sync python -m pytest -qs tests/trial_accessibility.py
```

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
for the script, notice and licenses. Run the four accepted rules in
the isolated world with messaging disabled. A failed page check, changed
document or incomplete frame inventory leaves a Gap. Save only verified
results linked to the triggering case.
