# Coverage Ledger

A saved plan is a private `<plan>.plan.json` with a derived `<plan>.md` beside
it. Change it only through these commands. They keep the links, merge
equivalent cases, count Dispositions and write Affected Views, Exclusions and
Gaps. Quote the JSON once in single quotes and escape apostrophes as `\u0027`.

## Plan

- **Seed once.** Every mapped rule, suggested value and omitted item enters
  the plan, so copy none of them. A `context` lookup with `--seed` already did
  this. Only when it printed no `Seeded` line, seed here. Use `--diff "<base>"`
  in place of the target for branch changes, and repeat the packet's
  `--paste @file`.
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans seed "<target>" --no-sync --name "<plan>"`
- **Take the IDs from the seed output.** Each Obligation follows its ID. For a
  value listed after `try:`, join the Obligation's ID, a colon and the value's
  name, for example `3f0c…:above`. Only if that output says lines were left
  out, read the inventory once.
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" context --no-sync --inventory "<target>"`
- **Save** claims, cases and decisions. Use several saves for a large plan.
  A case with a known ID replaces that case.
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans save "<plan>" --record '<JSON>'`
- **Finish** with `"final":true`. The save is refused while any Obligation is
  `unknown`, and it names them. Decide those, then save again.

```json
{"obligations":[{"id":"AC1","text":"A clerk can pay","origin":"jira","page":"/checkout","source":"PROJ-7 criterion 1"},{"id":"AC2","text":"Totals survive 1000 users","origin":"jira"}],"cases":[{"id":"C1","obligation_ids":["AC1"],"status":"PLANNED","intent":"CHECK BEHAVIOR","priority":"P1","category":"Happy path","source":"User this run","pages":["/checkout"],"prerequisites":["Clerk signed in"],"steps":"Open /checkout and inspect the form","expected":"Pay is visible","proof":"Form screenshot, passive errors"}],"dispositions":[{"ids":["AC2"],"disposition":"outside_browser","outside":"manual","reason":"Needs concurrent users"}],"rest":[{"disposition":"uncovered","reason":"Outside the core journey"}],"gaps":[{"text":"Ticket history unavailable","advisory":"mapping"}],"notes":["Storage not tested"],"final":true}
```

- **obligations** holds each ticket claim (`jira`) and each risk you found
  (`ai`). Mapped rules are already there.
- **cases** need one or more `obligation_ids`. PLANNED needs source, steps and
  expected. For UNCONFIRMED cases, put the proposed result in `expected`
  and its basis only in `source`. Use the basis text itself.
  BLOCKED needs a reason. `transition` and `protected` are booleans
  (`true` or `false`). Omit them when false.
  `shared`, `dependencies` and `fix_components` are arrays of ID strings.
  Omit them when empty. `fix_components` must be a subset of `dependencies`.
  Example: `"shared":["setting-id"],"dependencies":["web"],"fix_components":["web"]`.
- For `/dokimos:test`, save the printed Case Intent as `intent`. The seed
  supplies its basis automatically. For an exception to an inferred goal
  supply both `intent` and `intent_basis` (the specific user instruction or
  independent deployment citation). Keep `source` for the expectation.
- **dispositions** decides named Obligations no case checks: `excluded` (cite
  the evidence), `outside_browser` (with `outside` set to `unit`, `API` or
  `manual`), `uncovered`, `deferred`, `blocked` or `needs_confirmation`. For a
  linked Obligation the case decides. Use `partial` with a reason when the
  case checks only part of it.
- `automated` needs a `citation` with `page` (`app:/route`), `file`
  (`repo:path`), `line`, `revision`, `declaration` and `check`, as in
  `${CLAUDE_PLUGIN_ROOT}/skills/run/preview.md`. Dokimos opens the test and
  refuses a citation that is not current or is on another Page. It opens 20
  files per save and lists the rest. `automated` never supplies a live verdict.
- **rest** leaves every other `unknown` mapped rule open for one honest reason.
  Limit it with `kinds` or `pages`. It cannot decide a ticket claim or claim
  coverage.
- **gaps** need an `advisory` kind only under the advisory rules in
  `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md`.

## Confirm

Record only the user's own answer. It changes the UNCONFIRMED row alone.
Confirming a goal sends `intent`. Confirming a rule sends `expected`.
`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans confirm "<plan>" --record '[{"id":"C2","expected":"Delete is hidden","source":"No Delete for Viewers"}]'`

## Check

Compare the plan with the map before a later run. It changes nothing.
`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans check "<plan>" --no-sync`
Treat each listed Stale Case as in the report guide: keep its row and propose
a replacement. Seed a new plan for the changed rules. Trace the rule behind
each case listed as not checked.

## Start

Choose a batch and record its start in one command.
`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans start "<plan>" --run "<RUN>" --mode=regression`

- `smoke` picks about 7 P0–P1 cases, `regression` 20 up to P2 and
  `comprehensive` 20 of any priority. Use `--batch-size` for another size.
- `--next-batch` continues after the cases with a live PASS or FAIL in this
  plan's runs. BLOCKED and automated cases stay in line, and so does a case
  whose steps, expected result, links or claim text changed since.
- `--cases C1 C3` runs exactly those IDs.
- `--command test` verifies the full Ticket Scope at every priority, even
  when all cases are BLOCKED. Omit `--cases` and `--next-batch`.
  The Run Report lists unconfirmed cases linked only to Candidate Rules as
  Advisory leads when the plan has cases with confirmed expectations. They
  stay in the Test Plan and earn no verdict.
- `--emit-only` in place of `--run` prints the start for changes such as
  `observations`. Record it with the report command, and name that run in
  `--prior-runs` when you continue the plan.

The output holds the selected cases, Gaps, questions, notes and Outside-Browser
Checks. Deferred cases are already Gaps in the start.
