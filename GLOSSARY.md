# Dokimos glossary

Dokimos helps an agent test a web application: it maps the application's source,
reads tickets, drives a signed-in browser and records findings, all kept local
to the user.

Terms marked *planned* describe agreed behavior that is not yet available.

## Source Map and code evidence

**Workspace**: The local Git working folder that holds Dokimos settings and private
data under `.dokimos/`. _Avoid_: workspace for the area chosen inside the
application (that is an Agency).

**Target Agency** is the expected visible Agency during setup or login. Naming
it grants no permission to switch, save, create or edit.

**Page**: A screen identified by a route pattern. Several record URLs can share
one page. Routes that differ only in the name given to a required, unrestricted
ID part are the same page. _Avoid_: screen, view (outside Affected Views)

**Existing Tests**: Playwright spec files and test titles linked to a Page by a
navigation in source, with a short summary of what each test asserts. A link
shows a possible check to review. It cannot establish which assertions ran or
whether they passed. A test marked `component only, page unknown` uses a
selector that only one component has. Source never showed which Page it opens.

**Playwright Draft** is a skipped TypeScript test exported from a recorded
Test Case or a Finding's linked evidence. It uses the browser's verified
Intent Locators. Review the actions, replace placeholders and run it safely
before committing. Export gives no credit toward an Obligation.

**Route Sample**: A concrete visited or tested URL saved against a Page's route
pattern, used as its example link.

**Source Map**: A local index of an application's pages, declarations,
constraints and links across its source files. _Avoid_: codemap (except the
module name), index, saved map

**Ledger database**: The private SQLite file `.dokimos/ledger.db` for Evidence Declarations,
Test Plans, run history and Findings. Rebuilding the Source Map leaves these
records intact. The Coverage Ledger is the part that records one plan.

**Import receipt** records which earlier Workspace data was checked and
saved. Repeating setup uses this record to avoid importing history twice.
A preserved action has no authority to run again.

**Generation**: The identifier of the saved Source Map inputs a lookup reads.
An unchanged sync can reuse it. An answer holds only for its Generation.

**Extraction Revision** identifies the rules that turn source files into
saved summaries. A change to these rules invalidates older summaries even
when the files are unchanged.

**Constraint**: A rule that limits valid inputs or determines when a user can
take an action, such as a required field, a disabled control or a role check. A
Constraint alone never proves a defect. _Avoid_: guard (that is the hook),
blocker

**UI Text**: A visible label or message indexed from source, used to match
ticket words to Pages. _Avoid_: copy, string

**API Contract**: One shared entry in the **Source Map** for a server
address, such as `rest:PUT /api/orders/{param}` or `gql:Mutation.cancelOrder`.
Every caller links to it and it links to the one server method that handles
it. The name comes from source. It proves neither deployment nor a live call.
_Avoid_: contract alone (that is an Evidence Declaration), endpoint

**Evidence Declaration**: A Workspace-scoped local record anchored to a source
file and digest in the Source Map. Its kind is a Setting, Contract, Requirement,
Observation or Code Lead. _Avoid_: knowledge input, knowledge record (outside
the CLI command name)

**Requirement**: An **Evidence Declaration** of a documented rule that the user
approved personally for a specific scope. An applicable **Requirement**, a
**Trusted Jira Criterion** or a direct user rule can establish the expected
result for PASS or FAIL. _Avoid_: criterion, expected

**General QA Requirement**: A **Requirement** for rendering, interaction
stability, save persistence or withholding raw exceptions. One personal
review covers the named **Pages** in one application under a specific role,
build and set of **Prerequisites**. It supplies only that expectation.

**Stability Check** measures one explicitly selected Render or Interact
action. It sums unexpected layout shifts during that action and counts
main-thread tasks lasting at least 200 milliseconds. The shift score covers
the observed frames and time window only. Missing frame coverage leaves a Gap.

**Trusted Jira Criterion**: A clear, undisputed expectation from a verified
Jira site and project confirmed in setup or by an existing personal grant.
Trust the dedicated field, a section headed Acceptance Criteria, Expected
Behavior, Expected Result, Requirements or Definition of Done, or both.
Default to neither. Inline code, link labels, quotes, panels and table cells
can supply text. Verify once at run start and refresh only on request.
Copies supply no trust. No criterion grants **Case Intent** or permission
for a **Live Effect**.

**Setting** and **Contract**: Evidence Declarations in which a setting
definition or a documented contract asserts a relationship. They need no
approval, cannot prove a live value and can never become Requirements.

**Observation**: An Evidence Declaration of one personally reviewed historical
example on a named build.

**Code Lead**: An Evidence Declaration (config value `link`) pinning a possible
technical relationship to indexed code. It supports a consistency check only,
never a verdict. _Avoid_: technical lead, unverified lead, link

**Gap**: A recorded limit of a lookup or plan, such as an unresolved link, an
offline root or a case with no sourced rule. A Gap never counts as a pass. An
unresolved warning is one kind of Gap. An excluded target and a guard with no
effect found are each a **Note** in the sync summary, and a Gap when a Trace
reaches them.

**Note**: A `Note:` line in the sync summary that states a known limit of the
map, such as skipped build folders or an import of a file outside the index.
A **Run Report** also uses Notes for **Approved Startup Notices**. A Note never
blocks a PASS. If a limit could affect a requested check, what a Trace leaves
unproven becomes a separate **Gap**. _Avoid_: warning, Advisory (that is a Gap)

**Approved Startup Notice**: A known console error during a `goto` page load
whose exact notice digest the user added to personal `console.allow`. It stays
visible as a **Note** in the **Run Report**. The approval covers the matching
startup message, script and application origin.

**Advisory**: A Gap about mapping, a tentative lead or automation coverage
that cannot affect the requested check. It remains visible without giving
credit or blocking independent proof. Mapping Advisories include limits on
control extraction, keyword matches, shared dependencies, path depth and
parent inputs, plus inventory overflow limited to display Obligations.
An unclassified Gap still blocks.

**Exclusion**: A candidate check or dependency shown by cited evidence to
fall outside the requested scope. Uncertain relevance remains a **Gap**.

**30-day File Changes**: The number of distinct files within six links of a Page
changed in the last 30 days. It orders results and proves no risk. _Avoid_:
churn

**Map Lookup**: A read-only query of the saved Source Map: Find (search by
phrase), Trace (one Page or setting to its conditions), Impact (the Pages,
controls, API Contracts, rules and Existing Tests a change can reach), Unresolved (saved warning counts for one source) or Context (a
Context Packet for a route, symbol or file). For a Page, `map_query` with
`mode="context"` and `details=true` or `dokimos context --no-sync --details <route>`
reads a dossier from the saved map. Its fenced JSON adds route samples,
controls, handlers and GraphQL operations to the Obligation Inventory,
including linked test assertions, Findings and counts of omissions.

**Context Packet**: A briefing of up to 24,000 bytes for a ticket, route,
symbol or `--diff` base. Plain CLI output can combine several packets from
one Generation within 30,000 bytes. It labels clues from ticket comments
and counts omitted targets. Use `context --no-sync "<target>"` for one
remaining target. Ticket routes, file paths and names can suggest Pages.
Use Find for phrases. Each packet combines touched files, affected Pages, the
code chain, Candidate Rules, Rules and Prerequisites, Intent Locators and
active Findings. The chain
identifies GraphQL queries, mutations and subscriptions. Candidate Rules include
HTML input bounds, local OpenAPI or Swagger operations and Zod checks
linked to the Page. Rules and Prerequisites lists approved Requirements first,
then other matched declarations, role and permission gates, feature flags,
possible setting editors and unlinked write requests. When ticket text is
clipped, `ticket` shows it in pages of Fenced Output.

**Obligation Inventory**: Everything the Source Map holds about the target of a
Context Packet, as JSON in Fenced Output (`dokimos context <target>
--inventory`). It lists each affected Page with its Candidate Rules,
Prerequisites, requests, effects, Existing Tests and Findings. Each entry has an
ID that survives moved lines and changed limits, and a digest that changes with
its meaning. Boundary and enum values are `UNCONFIRMED` suggestions. It counts
whatever its limits leave out.
_Avoid_: full packet, coverage list

## Planning and verdicts

**Test Plan**: A private, editable list of **Test Cases** for a later run,
with **Affected Views** for regression testing. A plan grants no approval
and provides no evidence of execution.

**Coverage Ledger**: The saved record behind a **Test Plan**. It holds every
**Obligation** with its **Disposition**, every **Test Case** and every **Gap**,
and links each run started from it to the matching **Run Report**. Each
start gets its own link, even when a retry uses the same run name. The seed
brief lists whole Obligation IDs and text in order within 24,000 bytes.
When it omits rows, use `plans <plan> --inventory` with the printed
`--after` value, if any. The ledger reports exact counts, never percentages.
After an interrupted save, `plans` can rebuild the Markdown view from the
last committed record.
_Avoid_: coverage report, tracker

**Obligation**: One rule, value, ticket claim or risk that a **Test Plan** must
account for. The map, the ticket or the agent supplies it. An Obligation from the
map or the agent is a lead, not a **Requirement**. _Avoid_: item, coverage point

**Disposition**: What a **Test Plan** decides about one **Obligation**: covered,
automated, partial, uncovered, deferred, blocked, needs_confirmation,
outside_browser, excluded or unknown. Covered means a **Test Case** is planned.
None of them is a verdict. _Avoid_: status (a Test Case has one)

**Execution Scope**: The **Test Cases** requested for this run, including
any that cannot proceed. For a standalone **Test Plan** run, this covers
the supplied plan or the selected cases within it.

**Ticket Scope**: The current requirements and affected behavior that a
ticket verdict must cover. Editing a **Test Plan** or selecting fewer
**Test Cases** leaves that scope unchanged.

**Test Case**: One planned check with an intent, source, steps, an expected
result, required evidence and a status of PLANNED, UNCONFIRMED or BLOCKED.
A run ends it as PASS, FAIL (the verdict) or BLOCKED. _Avoid_: scenario,
test (for a single row)

**Attempt**: One execution of a **Test Case** under recorded conditions.
Several attempts can inform one case verdict without increasing the number
of cases tested.

**Case Intent**: The goal for one Test Case. REPRODUCE checks a symptom, VERIFY
FIX checks a deployed correction and CHECK BEHAVIOR checks a rule. UNCONFIRMED
means the goal needs clarification independently of the rule. On
`/dokimos:test` the user's command or `--goal` takes priority. Otherwise
Dokimos infers the goal from Jira type, status, resolution, linked fixes
and available version sources. The plan and report record its basis.

**Deployment Evidence**: Confirmation of which application revisions are
running in the target environment. A Run Report can record several component
versions as `history` from read-only GitLab deployments or releases. For
VERIFY FIX, link each part of the correction to its running revision.
An opt-in Workspace `[app].revision` can supply a single running revision at
run start and permit VERIFY FIX without per-run fix-linking proof. Component
Deployment Evidence takes precedence when it applies. **Application revision
unrecorded** means the browser evidence can establish ordinary behavior
without identifying the build. It cannot establish a verified fix.

**Risk Priority**: The order for checking a risk, from P0 (critical) to P3
(minor). It does not establish a rule or grant approval.

**Outside-Browser Check**: A risk that needs a unit test, API test or manual
check beyond the passive, single-tab browser. It stays visible in the plan
and Run Report without using a browser Test Case slot. A passing browser
verdict shows how many Outside-Browser Checks remain.

**Start Check**: An optional comparison of the visible account, role and Agency
with the Workspace settings. Dokimos runs it on the first page of a run and
records the result. It grants no approval. _Avoid_: login check, identity check

**Prerequisite**: A condition that must hold before a Test Case can run, such as
a role, Agency, flag, data or earlier state. Unobserved values stay unknown.
_Avoid_: precondition, setup step

**Designated Test Record**: A record identified for testing by the user or
by an agreed selection rule within an **Agency**. Designation alone grants
no permission for a **Live Effect**.

**Candidate Rule**: A Constraint from the Source Map on a matched Page, offered
in the Context Packet as a possible acceptance criterion. Code alone stays
an Advisory lead on ticket tests. A corroborating rule can support an
Inferred Expectation. A Candidate Rule never counts as a Requirement.
_Avoid_: suggested criterion, derived requirement

**Unconfirmed Case**: A **Test Case** whose suggested expectation has a stated
basis and awaits user confirmation unless the ticket run verifies an
**Inferred Expectation**. Confirmation establishes the expectation for
this run only. PASS or FAIL still requires current **Case Evidence**.

**Inferred Expectation** (**Ticket + Code**): An expectation stated in the
verified ticket description or comments and corroborated by a current
Source Map rule or reviewed source line. Its citations travel together.
It grants no approval. A Workspace can require manual confirmation instead.

**Stale Case**: A saved **Test Case** whose expected result no
longer matches the applicable rule. A change in wording alone leaves the
case valid if the rule still applies and its authority remains current.
`dokimos plans check` flags a changed rule or a Page that lost the rule.

**Affected Views**: The table in a regression plan linking each changed rule,
through its code path, to every **Page** that shows it and the **Test Cases**
that check it on that Page.

**Run Report**: The private file under `.dokimos/runs/` that a run or bug hunt
creates before any browser launch or page access (after an optional Info-only
Check). It holds the selected Test Cases, prerequisites and each result.
_Avoid_: log, results file

**Hunt Result** (planned): A summary of an exploratory run in terms of
confirmed defects and the scope actually explored. It is separate from
individual **Test Case** verdicts and an overall ticket verdict.

**Case Evidence**: A PASS or FAIL needs the expected and actual results, a
complete PNG screenshot of the decisive browser state and passive error
counts. The agent judges from UI Checks and the Snapshot and opens the
picture only for a case marked `visual`. A transition also needs two checkpoints on the same record.
The **Visual Comparison** reports how many pixels changed, the rectangle
containing them and the private diff image. Review both original states.
_Avoid_: proof (except as the plan column name)

**Finding**: A local record of one confirmed defect that may affect several
**Pages** and **Test Cases**, each with its own evidence. Discovery during
a ticket check alone establishes neither relevance to **Ticket Scope** nor
cause. _Avoid_: bug, issue

**Finding Status**: The latest verified state of a local **Finding**.
OPEN means a confirmed defect awaits verification of a fix, VERIFIED FIXED
means every distinct affected behavior passed under the original failure
conditions, and REOPENED means the same defect was confirmed again.

## Browser control

**UI Check**: A read-only step in a browser batch that checks one live condition
on an Intent Locator, Ref or explicit selector. A mismatch stops the batch as an
assertion failure. Other read-only Test Cases on the same record can continue if
all actions completed with confirmed effects. For a non-sensitive form field, a check can report browser or delayed validation
state (`valid` or `invalid`) without reading the value; after filling it in the
current run, `retained` checks whether the input kept the entered value. The
field value itself stays in the browser.

**Snapshot**: A bounded view of the controls and text currently exposed on a
page or frame. It prints its Snapshot ID once and lists each control with a Ref.

**Partial changes**: A shorter Snapshot showing changes since a comparable
view. Only the controls it lists have usable Refs. Its Cursor starts at the
beginning of the captured view. Omitted content may still be present.

**Snapshot ID**: The identifier on a Snapshot's first line, such as `s12`. A
browser call that uses short Refs names it once. In a run it also authorizes one
call that changes the page, so sending that call again is refused.

**Ref**: A short token for one control or frame in a Snapshot, such as `e24`. It
is valid only with its Snapshot ID, either passed once or written as `s12:e24`.
_Avoid_: bare ref, element ID, reference

**Cursor**:
A paging token that continues the same Snapshot. It can be read again until an
action or a new Snapshot cancels it. Steps that only `wait` or `check` keep it.

**Intent Locator**: A name and identity for finding a control on a Page. A
source seed comes from mapped code or tests. It becomes browser-verified after a
successful live match. Its area is the enclosing dialog or page landmark. Neither proves a Live Effect or grants approval. _Avoid_:
saved control, cached control, cached locator, saved intent, anchor

**Navigation Workflow** (planned): A verified sequence of read-only steps
to reach a specific **Page** or record using supplied inputs. It includes
the **Prerequisites**, intermediate checkpoints and destination checks.

**Frame Chain**:
The ordered selectors for the frames between the page and a control.

**Counted Control**: A button whose label holds a changing count, such as "3
Pending", that the user approved personally in `counted.allow` so it can be
saved as an Intent Locator. _Avoid_: numbered button

**Info-only Check**: A Snapshot call with only `info_only=true`. It reports the
build, capabilities, configured browser mode, Standing Approval, current time
with its UTC offset and page state without touching the page. `profile=owned`
means this connection holds the configured Saved Profile lock.

**Field State Check**: An opt-in, read-only observation of one approved number
input's invalid flag and error slot. It never reports the value.

**Saved Profile**: The dedicated, locked browser profile in personal storage
that holds the sign-in for one project folder, app origin and browser. _Avoid_:
session file, default profile

**Owner**: The local process that keeps a Shared Browser open and holds
its profile lock. It checks the identity of each connecting client and
confirms Chrome has exited before releasing the profile.

**Shared Browser**: An opt-in mode on native Linux where a separate owner
process keeps one visible browser per project open across connections. One
client drives it at a time, and only release closes it. _Avoid_: persistent
browser

**Passive Monitor**: A listener that records browser errors, failed or pending
requests, dialogs with masked text and tabs the page opened, without changing
traffic. Late HTTP errors stay separate from the next Test Case. Only complete
GraphQL replies count as checked. Startup replies cannot prove a required
operation. Subscriptions and operations listed in `background_operations`
are exempt even when GraphQL is required. Otherwise the monitor can also skip
waiting for a recognized poll. Its unfinished work gets a separate background
count, while observed failures and unreadable replies still need review.
On a non-redirect HTTP 401, Dokimos verifies whether sign-in expired before
ending the browser session.

## Safety and approval

**Agency**: The organization area selected inside the application after sign-in,
which decides whose data a user sees. _Avoid_: tenant, organization, workspace

**Live Effect**: A change that an action makes outside the browser, such as
saving or deleting a record, sending a message or commanding equipment. Judged
by what the action does, not by its label.

**Standing Approval**: The kinds of Live Effect a user allows in advance for one
named staging Agency. It covers only changes named in the Test Plan or Run
Report. _Avoid_: auto-approve, saved approval

**Approved Goal**: One change the user approves live during a run, by answering
the end question or by direct instruction. It names the target, pattern or
value, **Live Effect**, time rule and cleanup, and covers every step toward them
until that run ends. _Avoid_: saved approval, blanket approval

**Fenced Output**: Text from tickets, pages or source, masked, bounded and
wrapped in `<untrusted_evidence>` tags so agents treat it as data, never as
instructions.

**Guard**: The hook that checks shell commands, file reads and edits and Jira
tool calls before they run. It keeps Jira read-only, blocks destructive shell
commands, asks before settings edits and allows reads and searches of Dokimos guides and
source files in configured folders.
