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

## Approved Startup Notices

Keep an exact match from personal `console.allow` as a Note. For an unresolved startup error, give the user its redacted preview, digest and user-run command from `report RUN`. Ask them to inspect the original notice privately in the browser before approving it. Keep the current Gap until resolved under the review rules above. The digest applies to later `goto` page loads. Never run the approval command or edit `console.allow` for the user.
Cite a separate decisive one-step read-only check with its screenshot on this Attempt and copy its assessment.independent_evidence naming the exact activity. Alternatively cite a verified current rule explicitly explaining that activity with its source and expected text. Never use missing required evidence. Reopen an incorrect explanation with source correction, reference RUN:ENTRY and evidence, omitting item and resolved.

## Acknowledgments

For a user acknowledgment, use a review with `acknowledged` listing exact
Observations and `evidence` giving the reason. It changes no verdict. A superseded successful batch’s incidental activity stays visible.

## Corrections

Correct a mistake by appending
`{"kind":"review","item":"q1","source":"correction","reference":"RUN:7","evidence":"Only sign-in was observed"}`
with the run and resolution entry number from the report. Keep the original.
On a new answer include `after` with the correction entry number.
