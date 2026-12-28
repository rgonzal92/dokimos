# Intermittent symptoms

Plan independent Attempts before testing.
Use REPRODUCE to check whether the reported symptom occurs. VERIFY FIX
also needs Deployment Evidence linking the correction. Review the rule
and read-only scope first. Record one Test Case.

Use a local sequence only for an independently updating view. Confirm that
each new public sequence number identifies a fresh sample under the same
starting conditions. A clock or a new Snapshot alone proves nothing.
Never repeat a trigger, navigation or write. Block when isolation is uncertain.

Before the first read, set the Current decision's `live` markers, `revision`,
`conditions`, `checkpoint` and `intermittent`. For example, use this object
for `intermittent` when the approved checkpoint is a nonvisual status check.

```json
{"frequency":"About one in two updates","trigger":"Independent feed update","impact":"Wrong status","independence":"A new sequence number marks each independent calculation","threshold":5,"rationale":"At that rate five clean samples would miss the problem about once in 32 runs","generation":["#cycle","1"],"revision":"#revision","target":"css:#status","value":"text=Ready","visual":false}
```

Choose the threshold and explain why it fits the risk. For example,
at one loss per ten independent updates, 30 clean reads leave about a 4%
chance of missing that rate. A higher impact may need more proof.
Use 2–100 samples. Leave `visual` true for any visual claim.

Use the visible sequence selector and first positive number as text in
`generation`. Supply the visible revision selector inside `intermittent`.
Include the current Snapshot ID and any required row and frame in the batch.
Send **one** `browser_act` with the exact UI Check, for example
`{"op":"check","target":"css:#status","value":"text=Ready"}`, scoped as
required. Omit burst. Dokimos waits up to 1.5 seconds for
each next number, increments Attempts locally and starts no further checks
after 30 seconds. It keeps the first and last clean images, changes and
failures when safe. `last_clean` pairs an earlier batch ID with its image
when the sequence stops unexpectedly.

Render the report. Review each Attempt, including passive activity. Open the
images only when `visual` is true. Use the last Attempt number and batch ID for one assessment.
Confirm a recurrence only with decisive evidence of the symptom. A timeout
or insufficient samples leave verification BLOCKED. Never retry automatically.

## Planned repetitions

For planned repetitions of one nonvisual UI Check, keep the same case,
Attempt, conditions and record. Use one check per batch with
`snapshot=false` to keep the Refs. Set `screenshot=true` on the first and final verification of each sequence,
even after a separate navigation or wait batch. In between, omit
it only for identical checks on the same connection. Dokimos retains
each observation and captures changes in target, accessible state or
passive activity. Stop on unexpected effects. Assess the whole sequence
once, including every failure. A final success cannot erase a mismatch.
