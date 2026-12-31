# 3. Keep code evidence in the source map

> Current discovery uses the Source Map and scoped app facts. Reviewed Evidence Declarations were retired. Cached observations are contextual and can be invalidated by source changes.

Status: Accepted

## Decision

Keep static source evidence optional. Refresh configured repositories by
file digest and extraction revision. Rebuild derived links when their
inputs change. Read the saved Generation through isolated lookup workers.
A ticket, request or route can seed a plan without a configured source.

Keep verified locators and route samples across source refreshes. The
private ledger database owns run history, saved plans and `app_facts`.
Match learned observations to their route and operating context.
Invalidate facts when the referenced file changes. Show them as cached
observations and verify current behavior before relying on it.

For the paired route discovery results and the decision to retain
optional extractors, see the [benchmark](../extractor-benchmark.md).

## Consequences

Scope is limited to the supported syntax and supplied contracts. A reference can
explain a possible outcome without proving product intent or runtime behavior.
Use the direct commands from ADR-0001. Do not add an always-running service,
global path closure, compiler installation or embedding index without a
measured quality or cost problem. Compare exact indexed traversal with richer
analysis using the same evidence and budgets. A future change to the schema
needs a separate migration decision, exclusive maintenance, backup and restore
testing including browser clients.

## Amendment (2026-12-17)

Consistent with the ADR-0001 amendment, read-only saved-map queries (`find`,
`trace`, `impact`, `unresolved`, `context`) may also be served over the existing
stdio MCP connection via `map_query`. It reuses the exact same `db.snapshot()`
read queries, budgets, and fenced output formatters as the direct CLI commands
without introducing a separate background service, schema change, or write path.
Context accepts a route, symbol or source file from the saved Source Map. Find,
Trace and Context report the map time from the same snapshot as their evidence,
plus the running version and build.

## Map refresh and learned navigation (2026-12-18)

A refresh reconciles source seeds and Route Samples before removing unused
Pages. Keep Pages with a source link, Intent Locator, Route Sample, Finding,
navigation macro or learned Frame Chain. Trace uses the same declared route
as the Page index. A repair records the changed identity and counters in one
write. Once a repair loses an accessible name, later repairs preserve that
flag. A Context Packet counts the affected Intent Locators on the Pages it
covers.

## Existing Tests (2026-12-18)

Store masked test titles beside Playwright route and selector evidence. Rebuild
the Page links in namespaced metadata when reconciling navigation. Sync checks
the resolved digests of direct imports so a Page Object edit also refreshes
unchanged specs. Test names suggest what to review and cannot prove coverage.

## Helper calls in Impact

Follow saved local calls and event bindings. Exclude tentative links.
Paginate shared callers and preserve the exact counts of omitted results.

## Source controls and Frame Chains (2026-12-18)

Keep static JSX controls on the component Symbol. Follow resolved render
links to a single Page declaration and reconcile the result with Playwright
selectors on each refresh. Repeated or conflicting controls and dynamic
labels leave Gaps. Only one identifiable iframe can supply a Page default.
A handler reference is evidence to inspect before acting.

Store source ownership in namespaced metadata. Browser saves, hits and repairs
release that ownership, including for a matching Frame Chain. A refresh
removes only unchanged, unused seeds. Changing the source cannot erase a
browser-verified Intent Locator, even if the two identities were identical.

## Verify the live identity before reuse (2026-12-19)

A source hint without a Frame Chain can use the known Page frame. Reject a
matching control in an ancestor. Store the chain after a successful wait or
interaction and count subsequent uses separately. UI Checks use the full
identity and cannot repair or promote a hint.

When a stable selector survives but the saved role and accessible name no
longer match, stop before acting and flag the Intent Locator. Keep the original
identity for exact verification and disable further automatic repairs. An
Intent Locator has no record identity, so use current Snapshot Refs for
controls inside rows and list items.

## Partial maps and shared inputs (2026-12-20)

Keep every configured repository identity in the same transaction. A
missing directory at the start of a scan has no verification timestamp.
Include availability in the Generation and rebuild affected links from
available inputs. Withhold dependent declarations. A failed Git listing
or a change during scanning leaves the previous Generation intact.
An ordinary sync can restore the missing inputs.

Store bounded reader evidence on the existing symbols and links. Require
an unambiguous binding between a control and its source. Show a shared
dependency as a candidate. Keep standalone initialization separate from
the guarded parent message. A message path needs compatible frame routing,
origins, fields, state and a consuming expression. Keep writes injected
into a separate browser context out of the application's setting editors.

Resolve unqualified operation documents within their repository. For
server references prefer the same repository and check the mapped
API Contract. Check the HTTP method and route or GraphQL
binding. Where the application cannot be determined, record a Gap.
These links explain indexed code. Deployment and runtime delivery still
require independent verification.

## Finding evidence across Pages and runs

Keep the Finding ID, affected Page links and evidence bindings across
refreshes. Use a fingerprint as a lead. Distinct symptoms may need
separate IDs. The original private journal owns the observations and
the images remain bound to their digests. A missing or changed image
leaves an evidence gap. Rendering a report cannot change status.

## Verifying a Finding

Use OPEN, VERIFIED FIXED and REOPENED in the existing status column.
Active Page lookups include both OPEN and REOPENED. A past verification
can guide regression checks. It cannot supply evidence for a new case.

Make verification an explicit action. Match each original failure against
fresh case evidence in a single run on the confirmed corrected deployment.
Match the environment, scope, checkpoint, conditions and relevant
components. Preserve any API or accessibility target and require at
least the original sample count. A new record and changed wording are
permitted when the affected behavior and verification context match.
Only evidence from every distinct affected behavior permits verification.
Show missing coverage separately. A later confirmed recurrence reopens
the same ID.

Commit the observation IDs, evidence links, prior status check and new
state in one transaction. This keeps an interrupted write from advancing
the state without its evidence. Duplicate or delayed delivery must never
repeat a transition. Rendering a report never changes status.

Older clients cannot show all Page links or reopened defects. Preserve
the database, private journals and images together and use a client that
understands the status history before relying on an active defect list.


## TypeScript storage in 0.2

Separate the rebuildable Source Map in `.dokimos/map.db` from the durable
QA records in `.dokimos/ledger.db`. Sync owns map generations and reconciles
learned navigation in place. Preserve plans, learned observations,
run history and Findings. Use stable route names across the
two files because a rebuild can change numeric Page IDs.

Use a short-lived process for a read-only snapshot with a 250 ms default
deadline. The pinned SQLite binary lacks a progress callback. A timer in
the calling process can stop a blocked native query and report a Gap.
Verify the database and its side files, disable trusted schemas and require
query-only access.

During setup preserve the original database, plans, journals and images.
Check the earlier schema and integrity on a private copy. Commit plans,
reports, Findings and import receipts together.
Restore learned controls and samples from that record into the Source
Map. Repeating setup can resume between those commits. A sealed run
admits no replay. An earlier active run must still be finished.

## TypeScript refresh and lookup in 0.2.1

A refresh reads only configured repositories. Record their identities,
availability, Git state and file digests. Reuse a file's summary only when
its digest, extraction revision and direct dependencies still agree.
Recompute cross-file links and Page ownership from the current summaries.
A changed Page Object can invalidate a test even when its body is unchanged.

Use a separate refresh identifier to detect competing writers. A writer
that prepared against an older snapshot must yield to the published one.
Recheck the input listing and file identities before committing. A failed
listing inside a repository cannot authorize a wider directory scan.

Keep raw route declarations for source citations. Join them to normalized
Pages, retain browser-owned controls and preserve Route Samples without
their query strings. Resolve server references within the same repository
first. API Contracts (0.2.12) replace the earlier need for a unique frontend
and backend pair.

Run saved lookups with a read-only connection and a process deadline. A
Context Packet can cite open Findings from the ledger database. A
learned observation whose source digest changed needs review.

Compile the lookup and snapshot readers ahead of time. The 250 ms read
deadline includes process startup. Ship the bundles and their license
notices with the plugin and check them against source before running
the tests. Rebuild with `npm run build:readers` after source changes.

## SHA-256 digests (0.2.8)

Hash sources, Obligations, Findings and Evidence Declarations with the
SHA-256 built into Node. Earlier releases used BLAKE3 from a package. The
extraction revision makes an older Source Map ask for a sync. Do not
convert saved work. Older plans need review, an older declaration needs a
new digest and approval, and a repeated older Finding gets a new ID.
The `blake3_hash` column keeps its name because renaming it would
reject existing maps, which also hold learned Page knowledge.

## Local schema inputs

During sync, parse OpenAPI 3.0 and 3.1 and Swagger 2.0 documents in
memory as JSON, then with the yaml package. Allow merge keys and up to
100,000 uses of one alias, which large exports need. Restrict inputs to
regular files up to 2 MiB within a configured repository. Only follow
references within the document. Stop at cycles or after 32 references.
Preserve limitations on the affected operation across incremental syncs.

Keep the HTTP method with the route pattern. A unique matching operation
and a unique server action can both explain a request. Resolve Zod
bindings statically without loading the application. Store constraints
and links in the disposable map. Increment the extraction revision when
their meaning changes so cached files are reprocessed.

## Usage counters removed (0.2.10)

Map Lookups and `map sync` once counted calls, sizes and times in
`.dokimos/usage.json`. Only `/dokimos:audit` and its redacted summary read them.
Both were removed, so a Map Lookup now writes nothing. Dokimos ignores a
`usage.json` left by an earlier version and it can be deleted.

## Source Map schema 2 (0.2.11)

Schema 1 kept warnings, source ownership and Page Object names in `meta`,
joined tables on text and had no index for reverse links. On a synthetic
5,000-component application an unchanged sync took 19.5 seconds. With the
reverse index it takes under 6.

Key files by `file_id` and Route Samples by `page_id`. Keep links unique on
`(src, kind, dst)` and index them in reverse. Store unresolved references as
rows that name the declaration where resolution stopped. A warning about a
whole repository has no declaration or file.

A control read from source belongs to its component. `page_locators` attaches
it to each Page and holds that Page's Frame Chain, use counts and repairs, so
a repair on one Page never changes another. A sync replaces only links the
browser has not used. The selector strategy is computed from the saved
identity, because the browser compares every identity field before acting.

Upgrade a version 1 map when a client first opens it for writing. Save a
private `map-v1.db` beside it, then rebuild the tables in one transaction.
Keep Pages, Route Samples, learned controls, counters and Frame Chains. An
interruption leaves version 1 in place. The upgraded map asks for a sync
before a lookup. Older releases cannot open it. To go back, close every
client and restore `map-v1.db` as `map.db`, without its `-wal` and `-shm`
files. Anything learned since the upgrade is lost.

A source file edited during a sync no longer discards the whole refresh.
Save the text that was read and report a Gap on that file. The next sync
reads it again because its digest differs. A replaced folder, failed listing,
changed Git commit or newer completed sync still stops the refresh, because
the result could mix two revisions.

## API Contracts (0.2.12)

Give each server address one entry that every caller shares. Use
`rest:<METHOD> <path>` in lower case with `{param}` for any parameter, or
`gql:<Root>.<field>`. Cite the schema or OpenAPI file when there is one, then
the handler, then the request. Matching schema copies count as one. If copies
disagree, keep the links, withhold the rules and record the conflict.

This replaces the earlier rule that a link across repositories needs a unique
frontend and backend pair. Any number of callers and front ends can share a
contract. Only competing server handlers are ambiguous. A repository with its
own handler uses it. Otherwise the only handler across every configured
backend is used. Two unrelated applications in one Workspace can therefore
link when an address matches and a single handler exists, so map them
separately.

A fixed path segment beats a parameter. Route constraints such as `{id:guid}`
are dropped, so two actions that differ only by constraint are ambiguous.
A request's unknown base address is ignored. A base that adds a path prefix
leaves the request without a handler, which `map unresolved` reports.
A request to an address ending in `/graphql` only carries GraphQL operations,
so the operation's fields supply the API Contracts instead.

Follow a call on an injected interface to its one concrete class. Match type
names by namespace, `using` lines and aliases. Leave out abstract classes and
test projects. When several classes remain, use the one registered with
`AddScoped`, `AddTransient`, `AddSingleton` or `AddHttpClient`, or record the
call as ambiguous. Only methods reached from an endpoint, resolver or handler
get an entry. An index.scip still refines request, handler and validator links.

Read `[Route]` from the nearest controller class that has one and add every
inherited `[Authorize]`. `[AllowAnonymous]` removes them. This matches the web
framework and makes no claim about policies set in startup code.

## Impact report

Follow shared dependencies across the saved graph, including helpers
with many callers. Return the nearest matches first and paginate the
remaining results. Keep omitted paths and unresolved links visible.
Only materialize details for the entries being shown. A Page with no
linked test may still have coverage outside the indexed source.

## Keep an Intent Locator in its area (2026-12-28)

Store the enclosing dialogs, component hosts and page landmarks on the Page
link. Prefer a stable dialog ID. Use a safe title for a generated ID or to
distinguish generic dialog IDs. Never move a saved identity between areas. An
older link can learn the area from an exact match. Refuse repair without an area while
a dialog is open. UI Checks still cannot promote or repair a locator.

Capture the identity before dispatch. Save it only after the step succeeds,
the browser settles and safety checks pass. A burst shares one final wait.
Keep the regression flag on a verified name mismatch so a later repair
cannot hide it.

Format 3 rebuilds the version 2 Page links inside one transaction after
saving a private `map-v2.db`. Version 1 upgrades directly with its own backup.
Both start with unknown areas. To downgrade, follow the restore procedure
above using the backup for the original version.
