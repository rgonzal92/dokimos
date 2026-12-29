# Accessibility at a UI Check

Scan only when requested. Wait for the intended screen to settle and take a
fresh Snapshot. Use a single visible main-page UI Check with its Ref, screenshot,
batch `scan: true` and current `snapshot_id`. Take a new Snapshot after any
state change. Do not open a dialog, enter a frame or change data just to scan.

In the Test Case, `"accessibility": {}` requests advisory checks of the main
document. Use a public, stable `#id` for a region or `dialog` for one visible
open dialog. For a permitted same-origin frame, give up to four iframe IDs
from outside in. Choose the scope separately for each screen. For example

```json
{"accessibility":{"region":"dialog","frames":["#orders"],"required":"button-name"}}
```

Only require a rule the user confirmed for that scope. Record a Current
decision from User or User this run. Put the exact label on its own line in
`expected`, here `Accessibility button-name in #orders > dialog`. Use
`document` for the entire selected document. Omit `required` for advice.

| Automated rule | Checks | WCAG 2.2 subset |
| --- | --- | --- |
| button-name | Buttons have accessible names | A 4.1.2 |
| label | Form controls have labels | A 4.1.2 |
| image-alt | Images have alternatives or are marked decorative | A 1.1.1 |
| color-contrast | Text meets minimum contrast where measurable | AA 1.4.3 |

Review the screenshot and the numbered elements in the private Run Report.
Dokimos rechecks the original Ref, Page and any required live conditions,
including account, Agency, role and readiness. An account, Agency or role
change during the scan stops the run. A detected Page change or missing
screenshot leaves the Attempt BLOCKED.

A failed UI Check withholds the scan. The Run Report can show the same
`changed state` label even when the Page stayed stable. In that case,
`check_failed` and the verified picture can still prove a UI contradiction.
Never use the withheld scan as evidence.

Report advice and its Gaps separately. A missing region, skipped frame,
timeout or truncated scan can leave an independently verified UI Check
intact, including a failure. A Gap, manual review or inapplicable result
cannot prove a required pass. Use the usual Finding review for confirmed
failures.

Never claim WCAG conformance. Check keyboard operation, focus order,
visibility and return, and screen-reader announcements separately. Review
the meaning of names and alternatives with a person.
