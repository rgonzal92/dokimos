# Reviews of activity, acknowledgments and corrections

Record each review with the report command, or several independent ones as one group. Send a correction alone. None grants permission.

## Reset counts

When `browser_reset` prints `reset_id`, record its counts once outside cases.
Replace `RESET_ID` and the example counts with the exact ID and counts printed
together in that reply.
`{"kind":"review","reset_id":"RESET_ID","counts":{"unassigned_http":1}}`
Never invent an ID or repeat a reset for evidence. Never copy counts
from a saved batch.
Include `evidence` only when every count is explained. Keep Shared Browser
prior activity separate in a decision note. Omit `counts` and `reset_id`
when resolving an existing Gap.
Keep late HTTP errors outside the next Test Case. The recorded status
and opaque endpoint help identify the request but cannot establish cause.

## Unexplained activity

For Gaps such as `console in BATCH_ID` or `unassigned_graphql in BATCH_ID`,
resolve only the exact entries in the
rendered report that independent evidence explains, except as below. Cite that evidence.
Record plain acknowledgements in `acknowledged` with a reason. They clear nothing.
A user can accept a `console` or `incomplete_requests` entry that nothing on the page explains, but only from a `Prerequisite` batch that starts with `goto` and completes or stops at `wait_timeout`. Ask once at the end for all such entries. Give each batch and count, and for console errors suggest reading the message in the browser console (or private `console-raw.jsonl` when enabled) first. Record one review per entry, together in one group, with the user's exact words in `reference`: `{"kind":"review","resolved":["console in BATCH_ID"],"source":"user","reference":"Yes, that notice is known","evidence":"User knows this startup notice"}`. The entry stays in the report. The same applies to `console in start-check.N` and `incomplete_requests in start-check.N` from a Start Check. Never infer consent, and never ask this for a tested Attempt, a verified visit, `graphql_incomplete` or another kind.
To explain one activity use `{"kind":"review","resolved":["console in BATCH_ID"],"source":"observation","reference":"CHECK_BATCH","evidence":"console in BATCH_ID explained by the indicator"}`.

Cite a separate, clean, decisive one-step UI Check with its screenshot
on this Attempt, record and deployment. Copy its assessment.independent_evidence
naming the exact activity. Alternatively cite the verified Current rule
explicitly naming the signal, with its exact source and expected text.
Leave incomplete, required and errored activity open except for the
opening acceptance above. Reopen an incorrect explanation with source
correction, reference RUN:ENTRY and evidence, omitting item and resolved.

An unresolved assigned signal blocks its Test Case and the run across
Attempts. Only a console warning on a completed, otherwise passing read
can become incidental after a later proven matching read in the same
scope, record and known deployment. Keep both assessments. Exclude setup,
faults, protected work, possible changes and required or special checks.
For an unresolvable Gap, preserve the history and obtain separate
authorization for a fresh run before seeking credit. See [recovery](recovery.md).

## Approved Startup Notices

Keep an exact match from trusted `[app].known_startup_errors` as a Note. For an unresolved startup error, give the user its redacted preview from `report RUN` and ask them to inspect the original notice privately in the browser before adding it to `[app].known_startup_errors` and confirming workspace trust. Keep the current Gap until resolved under the review rules above. Configured entries apply to later `goto` page loads on matching origins.

## Acknowledgments

For a user acknowledgment, use a review with `acknowledged` listing exact
Observations and `evidence` giving the reason. It changes no verdict.

## Corrections

Correct a mistake by appending
`{"kind":"review","item":"q1","source":"correction","reference":"RUN:7","evidence":"Only sign-in was observed"}`
with the run and resolution entry number from the report. Keep the original.
On a new answer include `after` with the correction entry number.
