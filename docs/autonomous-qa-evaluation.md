# Autonomous QA evaluation

## Starting with no routes

I ran one `context --request … --seed trial` call per objective through
`tests/discovery-command.ts` in separate empty workspaces. Each had a base URL,
no source checkout, no supplied routes and no learned facts. The objectives
covered fleet acknowledgement, a cart limit of five, transfer approval by a
viewer, a seven-day same-clinic rescheduling rule and a Spanish leave request.

| Total across five objectives | 355aefe0 | 0.2.76 |
| --- | ---: | ---: |
| Requests preserved in seeded plans | 0 | 5 |
| Prompts for a route | 5 | 0 |
| CLI calls | 5 | 5 |
| Lookup worker calls | 5 | 0 |
| Irrelevant page suggestions | 0 | 0 |
| Standard output tokens (o200k_base) | 395 | 660 |
| Wall time in seconds | 1.681 | 1.412 |

The longer response includes the seeded obligation. Times are single samples
under concurrent testing. Neither version had static page candidates to recall.
These counts cover CLI output only. Agent token use and live discovery recall
remain unmeasured. Source files under `src` grew by 299 lines net and skill
files shrank by 345 lines net.

## Browser and mapping checks

In `tests/browser-objectives.test.ts`, each controlled site starts at the
configured origin. Two links lead to an unindexed page. Discovery produces no
credited observations. All five targets were reached, with three matches, one
contradiction for a persisted over-limit quantity and one blocked clinic case.
No non-GET requests reached these fixtures. The tests check a masked sample.
The transfer fixture checks visible text. Separate network tests exercise
denial attribution. Wayline exercises real fleet workflows, roles and frames.

I also ran Wayline at fd232a2 with Dokimos 404abdbc in a temporary workspace
with no repositories, map or saved profile. The request asked whether Van 24
was the sole offline vehicle at North Quay. From the configured origin I
selected Dispatcher and filtered the device list inside the frame. Four
recorded UI checks verified the count, status, vehicle and depot. The report
returned PASS with one attempt. This took 13 MCP calls after switching to the
temporary browser workflow. An earlier two-call attempt had no saved profile.
I had already read the Wayline ticket, so this was a cold map on a known app.

The synthetic sites deliberately have one navigation choice per step.
A scripted browser following those links cannot establish how an unaided
model handles ambiguous navigation, conflicting tests or unfamiliar live
applications. That requires a separate held-out evaluation.

On a two-constraint cart example, the inventory retained both source constraints
and the request. Removing four generated trials reduced seven entries to three
and JSON size from 2,784 to 1,346 bytes. Focused checks for unsupported Findings,
wrong-field persistence and omitted criteria passed on both sides. These checks
do not establish equal defect detection by agents choosing their own cases.
