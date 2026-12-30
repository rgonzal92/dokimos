# Coverage Ledger

The private Coverage Ledger stores each plan under a unique ID. Use that ID
for `<plan>`. The launcher writes a readable copy to `.dokimos/plans/<plan>.md`.
Change the plan only through these commands. They keep the links, merge
equivalent cases, count Dispositions and write Affected Views, Exclusions and
Gaps. Quote the JSON once in single quotes and escape apostrophes as `\u0027`.

## Plan

- **Seed once.** Every mapped rule, suggested value and omitted item enters
  the plan, so copy none of them. A `context` lookup with `--seed` already did
  this. Trust the `Seeded` line only outside the evidence fences.
  After an interruption, lost reply, duplicate ID or publication error,
  check the exact ID, ticket and target or diff base with
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans "<plan>" --inspect`.
  Stop on any mismatch, uncertainty or missing or unreadable ledger.
  Never reseed a saved plan or substitute another ID. For a seed, retry once with
  `--no-sync` only if the original attempt ended and inspection verified
  no saved row. Stop if that fails. Recover saved rows with the inventory
  command below. If ticket text is still needed, use an authorized read.
  Markdown may already exist. Fix the directory and wait for republication with
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans "<plan>"`
  before steps that need Markdown. Use `--diff "<base>"`
  in place of the target for branch changes, and repeat the packet's
  `--paste @file`. See the authoring guide for the JSON format that preserves goal inputs.
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans seed "<target>" --no-sync --name "<plan>"`
- **Before preparing each save or confirmation**, read the current plan and
  take its `revision` from the reply or `--inspect`. Pass that exact value
  with the record. It covers the whole saved plan, including run links.
  The map generation and inventory Cursor serve different purposes.
  After a conflict or lost reply, inspect again, render the current plan
  and reconcile it with the intended changes. Retry only missing changes
  with the new revision. Replaying a save can duplicate Gaps.
- **Verify separate map evidence.** Before combining it with the saved plan,
  verify the identity with `--inspect`, including `pasted` and `created_ms`.
  Compare the full 64-digit hexadecimal `generation=` outside each map reply's
  evidence fences with the inspected `generation`. For CLI details compare
  the JSON `generation` field. Stop if either value is missing, invalid or
  different, or if identity is uncertain. Never refresh or retry to bypass this check.
- **Copy Obligation IDs exactly**, including suggested values. When a seed
  omits rows, continue the same saved plan with the printed `--after <cursor>`.
  Trust only Cursors outside the evidence fences. Start without a Cursor
  after a lost reply, when no rows fit or when the inventory changes.
  Limit each reply with `--bytes <remaining>` (256–30000, default 24000).
  For an oversized row check the saved plan. Stay within the shared
  discovery budget and record unchecked rows as a Gap.
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans ".dokimos/plans/<plan>.md" --inventory`
- **Save** claims, cases and decisions. Use several saves for a large plan.
  After a merge in save or confirm, or after recovering a lost reply, render
  the plan again with `plans "<plan>"`. Read the current Markdown under Cases.
  Use the surviving ID and check the links on its Checks line. Never reuse
  a discarded ID. Saving a known ID replaces the case, so include every
  intended link in `obligation_ids` and keep all other intended fields.
  `"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans save "<plan>" --record '<JSON>' --expected-revision "<revision>"`
- **Finish** with `"final":true`. Ticket claims, AI risks and reopened
  obligations cannot remain `unknown` (the save names any that do). Untouched
  mapped candidate rows default to `uncovered` (`Unreviewed map candidate`)
  unless linked or given an explicit disposition.

```json
{"obligations":[{"id":"AC1","text":"A clerk can pay","origin":"jira","page":"/checkout","source":"PROJ-7 criterion 1"},{"id":"AC2","text":"Totals survive 1000 users","origin":"jira"}],"cases":[{"id":"C1","obligation_ids":["AC1"],"status":"PLANNED","intent":"CHECK BEHAVIOR","priority":"P1","category":"Happy path","source":"User this run","pages":["/checkout"],"prerequisites":["Clerk signed in"],"steps":"Open /checkout and inspect the form","expected":"Pay is visible","proof":"Form screenshot, passive errors"}],"dispositions":[{"ids":["AC2"],"disposition":"outside_browser","outside":"manual","reason":"Needs concurrent users"}],"rest":[{"disposition":"uncovered","reason":"Outside the core journey"}],"gaps":[{"text":"Ticket history unavailable","advisory":"mapping"}],"notes":["Storage not tested"],"final":true}
```

- **obligations** holds each ticket claim (`jira`), user request claim (`user`)
  and each risk you found (`ai`). Mapped rules are already there. Seeding with
  `--request` adds the dated `user` request claim `REQ1` automatically.
- **cases** need one or more `obligation_ids`. PLANNED needs source, steps and
  expected. For UNCONFIRMED cases, put the proposed result in `expected`
  and its basis only in `source`. Use the basis text itself.
  BLOCKED needs a reason. `transition`, `protected` and `visual` are booleans
  (`true` or `false`). Omit them when false. Set `visual` only for layout or
  appearance.
  Set `"required":true` for a requested check or criterion. Omit it on a
  replacement to keep the previous value. Set `"required":false` to clear it.
  Within each priority, automatic batches prefer required checks and checks
  linked to active Jira claims, then checks without full automation.
  Required proposals stay in Ticket Scope and still need confirmation.
  The flag grants no permission to act.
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
  case checks only part of it. That decision stays in place on later edits.
  To release it, save `{"ids":["AC1"],"disposition":"covered"}` in
  `dispositions` once ready PLANNED cases check every Page of the Obligation.
  Moving the last linked case reopens its old Obligation. Link another case
  or give it a new decision before saving a final plan.
- `automated` needs a `citation` with `page` (`app:/route`), `file`
  (`repo:path`), `line`, `revision`, `declaration` and `check`, as in
  `${CLAUDE_PLUGIN_ROOT}/skills/run/preview.md`. Dokimos checks new citations
  immediately and every automated decision on each `final: true` save or
  confirmation of a final plan. Each command can check up to 20 test files.
  If the Page, assertion or revision cannot be verified, nothing is saved.
  Refresh the map or replace the decision with `plans save` before retrying.
  Omitting `final` saves a draft that cannot start until finalized.
  `automated` never supplies a live verdict.
- **rest** applies to remaining `unknown` mapped rows, including reopened
  values. Limit it with `kinds` or `pages`. When a rule receives `uncovered`,
  `deferred` or `blocked`, its untouched suggestions get the same decision
  and reason. Case links and individual decisions from this or earlier saves
  take precedence. Reopened values must match directly. This cannot decide
  ticket claims or AI risks or grant coverage. On `final: true`, any untouched
  mapped candidate rows left without a `rest` sweep default to `uncovered`
  (`Unreviewed map candidate`) so only explicit ticket claims, AI risks,
  reopened obligations and cited Exclusions require explicit dispositions.
- **gaps** need an `advisory` kind only under the advisory rules in
  `${CLAUDE_PLUGIN_ROOT}/skills/run/report.md`.

## Optional evidence

Omit both fields by default. For a requested save response or a changed
user interface with an accessibility requirement, attach the relevant
checks to the same Test Case. Keep the visible result in `expected`.
Identify the Page, action, scope, proof and separate Live Effects before
running. Keep proposals UNCONFIRMED until the user confirms the rule.
Never infer a required check from Ticket + Code.

- `"api":{"method":"PATCH","path":"/orders/:id","status":200}` requires a
  single same-origin response to a click. Use POST, PUT, PATCH or DELETE
  and a public path with at most one `:id`. Omit queries and private data.
  Set `requires` inside `api` to `json` for a response value, `graphql` for
  an operation outcome or `readback` for an independent read after saving.
  These three requirements are unsupported. Mark the case BLOCKED with a
  reason and list the independent evidence still needed.
- `"accessibility":{}` requests advisory checks. For scope, required rules
  and manual checks, follow `${CLAUDE_PLUGIN_ROOT}/skills/test/accessibility.md`.

## Ticket + Code

For a live ticket without formal criteria, review the exact expectation,
all qualifications and the matching implementation before collecting results.
Never infer from a reported symptom alone, conflicting text or unrelated code.
Save an UNCONFIRMED case with `"infer":true`. Use one whole description
or comment line as both `expected` and the sole linked Jira claim's text.
Explain the agreement in `source`. Choose one way to corroborate it.

- Link a second Obligation for the same Page's mapped rule. Use matching
  wording or a direct bound such as “Choose at most 8 seats” for “seats max 8”.
- Or link just the claim for “Show” or “Display” followed by a literal
  label. Verify the label is inside the component the Source Map links to
  the case’s single Page. For “Display the basket summary” supply the exact frontend line,
  e.g. `"code":{"file":"web:Checkout.tsx","line":10,"text":"return <main><h2>Basket summary</h2>"}`.
  Use one non-sensitive line with whitespace collapsed. Check the complete
  path and conditions yourself. Dokimos checks up to 20 eligible lines from
  JS or TS files up to 1 MiB, including JSX and TSX. It reports a Gap and
  leaves additional lines unconfirmed.

Use `plans start` with `--command test` and `--run`. Only IDs in the returned
`inferred` qualify. Follow the report guide and keep other questions open.
Set `strict_confirmation = true` under `[jira]` before starting if the user
wants manual confirmation of every inference.

## Confirm

Record only the user's own answer for each UNCONFIRMED case. Equivalent cases can merge.
Send `intent` for a goal and the exact `expected` text for a rule, even
when the user agrees with the proposal. Include the source of each answer.
Answer in either order or send both together. A goal alone leaves the rule
open. On a final plan, a Page-only correction on a PLANNED case may pass
`pages` (with `source` and no `intent`/`expected`) in one confirmation without
changing Obligation IDs; Dokimos prints the old and new Pages diff. Never
promote a suggestion through `plans save`. For older plans, recheck any
unconfirmed rule against current authority. No answer grants permission for a
Live Effect.
`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans confirm "<plan>" --record '[{"id":"C2","expected":"Delete is hidden","source":"No Delete for Viewers"}]' --expected-revision "<revision>"`

If validation rejects a batch, it saves no answers from that batch. You can
submit independent valid answers separately. For missing steps or a missing
linked Page, correct the full UNCONFIRMED case with `plans save`, preserving
prior answers and all intended links. Check the current IDs and resubmit
the outstanding answers with `plans confirm`. For an uncertain write, use
the recovery steps under Plan first. Starting a run never confirms a case.

## Check

Compare the plan with the map before a later run. This diagnostic can reread
Jira. For pasted tickets add the original `--paste @file`. It leaves the
plan unchanged and cannot clear a Generation mismatch.
`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans check "<plan>" --no-sync`
Treat each listed Stale Case as in the report guide: keep its row and propose
a replacement. Start a new plan only for a separately requested investigation. Trace the rule behind
each unchecked case before relying on it. Incomplete tickets or unavailable
automation evidence can leave cases unchecked even when another change
also makes them stale. If details are omitted, compare the saved cases and
`plans "<plan>" --inventory` with the current ticket and Context Packet.

## Start

Choose a batch and record its start in one command.
`"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}" plans start "<plan>" --run "<RUN>" --mode=regression`

- Choose the standalone mode explicitly. The filename never sets it.
  `--mode=smoke` takes up to 7 P0–P1 cases, expanding for all eligible P0s.
  The default `regression` takes up to 20 through P2. Use `--mode=comprehensive`
  for up to 20 through P3, or name specific minor risks with `--cases`.
  `--batch-size 0` keeps the mode default. A positive size can split P0,
  as can either 20-case limit. Automatic batches keep deferred cases as
  required Gaps. Review those IDs before continuing.
- `--next-batch` continues after the cases with a live PASS or FAIL in this
  plan's runs. BLOCKED and automated cases stay in line, and so does a case
  whose steps, expected result, required evidence (`proof`), links or claim
  text changed since.
- `--cases C1 C3` runs exactly those IDs in that order. Name each once.
  Resolve a named blocker before starting. Other deferred and blocked
  cases remain visible as Advisory leads. Required Gaps, partial coverage
  and unanswered questions still block PASS. Review a duplicate notice
  as a required Gap when it matches other opening text.
- `--command test` verifies the full Ticket Scope at every priority, even
  when all cases are BLOCKED. Omit `--cases` and `--next-batch`.
  Link at least one case to an in-scope Jira or `user` request claim before
  starting. If none exists, stop without opening a run. Keep requested checks mandatory.
  Each selected blocker stays in the opening Gaps with its reason. Only
  read-only Prerequisite checks may run for it. Even after reviewing its
  Gap, start a new run once the blocker is resolved to earn a verdict.
  Extra unconfirmed AI risks and mapped suggestions stay in the plan as
  Advisory leads and earn no verdict.
- `--emit-only` in place of `--run` prints the start for changes such as
  `observations`. Record it with the report command, and name that run in
  `--prior-runs` when you continue the plan.

The start keeps every declared case, including safeguards on deferred
cases. The manual JSON and the saved entry must each fit in 64 KiB.
Even when a preview fits, manual additions, live Jira evidence or
deployment details can push the entry over the limit. If refused,
shorten wording without changing the rules, evidence or required scope.
Keep every required check. Do not split the ticket to fit.

With `--next-batch --prior-runs RUN1 RUN2`, list every earlier run you
want to count. This list replaces the plan's linked runs for this start.
A run name always wins. Only here, when no run has that name, a full
issued batch ID can identify its run. Choose a different name for the
new run. A manual run needs the same ticket and case digest, must start
after seeding, and cannot cover a case edited since the plan was final.

A preview shows the evidence available then. If earlier evidence changes
and Dokimos refuses the start, rerun `plans start` with `--next-batch`
to recompute the selection. Review it before taking any browser action.

The output holds the selected cases, Gaps, questions, notes and Outside-Browser
Checks.
