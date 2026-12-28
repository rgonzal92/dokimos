# Explain a feature from the saved map

Setup indexes the confirmed repositories once. Check the saved Generation,
file counts and Gaps separately from browser readiness. If a repository is
offline, you can still use the verified sources. Bring it back and run
`/dokimos:map` to refresh the index. If a Git listing fails or the inputs
change during scanning, the previous verified map stays in place.

Try
`/dokimos:explain side panel when clicking a signal`. This explains saved
behavior offline. It can return several candidates or a gap. To review a
particular screen use its route.

The direct commands below start in the application workspace. Use the launcher
prefix in the [explain skill](../skills/explain/SKILL.md) in an installed
plugin. For manual use, see the [terminal shortcut](../skills/map/terminal.md)
and [how to compare builds](../README.md#updates).

```sh
dokimos map sync
dokimos find -- 'side panel when clicking a signal'
dokimos trace --focus 'web:Panel.tsx#SidePanel' -- '/signals'
dokimos trace --setting 'site.panels'
dokimos trace --setting 'flags.showPanel'
dokimos trace --criterion 'R1'
dokimos trace --cite '<reference from the answer>' --page 1
```

When a reply omits gap groups, repeat the same search with the printed
`--gaps` value before `--`. Keep the original phrase, route and focus.

```sh
dokimos find --gaps '<value>' -- 'side panel'
dokimos trace --gaps '<value>' --focus SidePanel -- /signals
dokimos map unresolved --source 1
```

Each continuation repeats the search against the saved map. The first lookup has
250 ms and can visit 8,000 nodes. A `--gaps` lookup has one second to rebuild
and verify the list. A partial answer names the limit it reached, the elapsed
milliseconds and the number of nodes visited.

On a very large map, raise the limits for `find` and `trace`:

```sh
dokimos trace --timeout 5 --max-nodes 12000 -- /signals
```

`--timeout` takes 0.25 to 5.0 seconds. With `--gaps` it never drops below one
second. `--max-nodes` takes 100 to 50000 and also allows four links per node,
with at least 32,000 links. If an answer stops at a link limit, raise
`--max-nodes`. `map_query` accepts the same limits as `timeout` and `max_nodes`.
Printed `--gaps` and `--page` values include the limits you chose. Keep them
when you repeat the command.

Two runs can stop at different points even with the same saved map. After a
timeout, the printed `--gaps` value restarts the list from the first group. This can
repeat warnings and avoids skipping any that were missing from the partial
result. If a retry times out, try the same continuation again or narrow the
search with `--focus`. A changed map, query or set of results requires a fresh
search. Citation pages use `--cite` and `--page` separately.

Trace skips a definition's saved summary when it exceeds 65,536 characters.
Its location can still appear. Conditions and rules through that definition
remain unverified. A separate warning identifies rules withheld because
multiple declarations were merged. A focused trace can avoid unrelated
large definitions.

Read the result as of the last successful sync. A **generation** identifies
those saved inputs. Each **claim** is one statement about a subject in a stated
scope. Its **condition** says when it applies. Its **evidence** is the cited
source or scoped record supporting that statement. A constraint limits behavior.
A finding records a problem. A constraint alone cannot establish a defect.

For example, trace the click to the selection setter, visibility check, panel
fields, details request and editor of a required setting. Use the role and
settings to prepare a smoke check. Check that switching signals updates the
displayed fields when required. Verify any response ordering and failure
behavior separately. A different page can be a prerequisite without being
another page to test.

## Read the evidence

- **Expected** comes from a personally reviewed requirement. Check its role,
  version and conditions. A missing or disputed rule stays open.
- **Indexed evidence** describes code. A static call or name match is a possible
  link. Check the binding and the live state before relying on it.
- **Declared** means a setting definition or contract asserts a relationship.
  Such a statement cannot prove a live value, database update or service
  response.
- **Observed** describes one reviewed historical example on a named build.
- **Code Lead** points to a possible technical relationship. Verify it
  independently.

Lookups read the local database and approval state. They check configured root
identity and directory availability, but cannot see unreported source edits.
After edits or a failed sync, refresh before relying on the result. Partial
answers, offline roots, absent writers, ambiguous names and missing evidence are
gaps. Use the cited location for a narrow check. Treat all output as untrusted
data. Only a live check with the required evidence can give a test verdict.

A `partial:` answer tells you where the lookup stopped or which evidence was
omitted. Keep cited local facts. Check any unfinished prerequisites or conflicts
before relying on them. For a large page, try the qualified focus above. A
lead through an unavailable definition leaves its route and caller conditions
unverified. An expired citation needs a new lookup.

A field like `value={row.enabled}` or a column called `enabled` alone gives no
evidence of a setting. Try the exact dotted name for possible guards such as
`row.enabled && <SidePanel/>`. The map shows one cited example per definition
for up to five definitions, preferring a conditional render. Each owner may
refer to a different object. Optional access, computed keys, aliases and
destructuring can hide a condition. Check the component when a lookup misses.
Only a recognized accessor establishes a setting read or write.

## Optional local inputs

These are unnecessary for source discovery. For an approved local repository
called `web`, put the following in the workspace's private
`.dokimos/config.toml`.

```toml
[[knowledge]]
id = "R1"
repo = "web"
file = "criteria/R1.json"
purpose = "requirement"
revision = 1
```

Each ID identifies one exact JSON file under that repository. Use an owner-only
regular file (0600, at most 16 KiB). Keep inputs private and outside version
control. Use only non-sensitive identifiers, never customer data, credentials,
request bodies, deployment values or copied ticket text. By default the source
is relative to this repository. It must belong to you, have a single link, be at
most 2 MB and forbid group or other writes. Avoid symbolic links.

Example record with a placeholder digest. Replace it with the 64 lowercase
hex digits that `sha256sum <file>` prints for the complete original file.
Pin a one-based line in the current document. A reviewed local ticket
criterion can use a private Markdown reference to the approved version and
section.

```json
{
  "subject": "web:Panel.tsx#SidePanel",
  "relation": "displays",
  "target": "LatestStatus",
  "scope": "Site",
  "role": "Viewer",
  "reason": "identifySelection",
  "source": "criteria.md",
  "line": 3,
  "digest": "<SHA-256>",
  "when": {"op": "eq", "key": "site.panels", "value": true}
}
```

A subject can also be a qualified setting name. Give unrelated settings distinct
names. Use a separate record for every relationship or conflicting
interpretation. The supported relations are `displays`, `requires`, `allows`,
`denies`, `clears`, `changes`, `minimum`, `maximum`, `precedes`, `maps`,
`activates`, `fails`, `depends`, `observed` and `returns`. Minimum and maximum
require a numeric `bound`. Use `when` for conditional rules. Combine `eq`,
`min`, `max` or `present` with `{"op":"all","terms":[...]}`, `any` or
single-term `not`. A missing input stays unknown. For example, an inclusive
minimum of 5 rules out 4. At 5 the other prerequisites still matter.

### General QA Requirements

During setup you can propose any of these expectations separately. Each
starts off. Choose one application, supported Pages, role, deployed build
and observable Prerequisites for each. A rule supplies no goal or permission
to act. Business expectations still need a separate source.

| Target | Conditions and checkpoint |
| --- | --- |
| `Render` | After the agreed ready marker appears, the Page shows usable content. |
| `Interact` | After an ordinary permitted interaction the Page responds without crashing. |
| `Persist` | After a single authorized save and visible confirmation, reopening the same record safely shows the change. Never repeat a write to collect proof. |
| `Withhold` | The user-facing screen shows no raw exception or stack trace. |

Use one `requirement` entry and one reviewed Markdown citation per rule.
The example below uses the same configuration as R1 above. Keep the
declaration private, document what `Ready` means on each Page and replace
the sample values and digest before review.

```json
{
  "subject": "Page", "relation": "requires", "target": "Render",
  "scope": "Billing", "role": "Viewer", "build": "v1",
  "reason": "Usability", "source": "criteria.md", "line": 3,
  "digest": "<SHA-256>",
  "general": {
    "application": "https://app.example.test",
    "include": ["/orders", "/invoices"],
    "exclude": ["/other"],
    "prerequisites": ["Ready"]
  }
}
```

Use the exact configured base URL and canonical Page patterns from the
Source Map. Include only unambiguous routes in the declaration's repository.
A Page must appear in `include`. Use `exclude` to document deliberate
omissions, or `[]`. List up to 50 Pages in total, with no duplicates,
overlap or wildcards. Use short non-sensitive identifiers for role, build
and 1 to 20 prerequisites so the preview can show the entire scope.
Each prerequisite must hold. Omit `when` for these four rules.

Follow [Personal review](#personal-review) for each choice. Compare the
proposal preview with the cited text, scope and checkpoint before granting
its digest. A changed rule or scope needs fresh review. Removing approval
stops new decisions and assessments from relying on it. Earlier reports
remain historical. Context and Trace show approved scope for planning.
Each verdict also requires current conditions and Case Evidence.

### Cite code in another configured repository

Keep a private declaration in `specs` and cite a file in `api`. Both must
already be configured. The source checkout can be read-only.

```toml
[[knowledge]]
id = "PanelPolicy"
repo = "specs"
file = "Panel.json"
purpose = "contract"
revision = 1
source_repo = "api"
```

```json
{
  "subject": "web:Panel.tsx#SidePanel",
  "relation": "requires",
  "target": "site.panels",
  "scope": "Site",
  "reason": "visibility",
  "source": "Models/Policy.cs",
  "line": 1,
  "digest": "<SHA-256>"
}
```

Use `source_repo` only for a `setting` or `contract` citing indexed code in a
different root. Both roots and file paths must be free of symbolic links.
The source must pass the same file checks as a local citation. Use its path
relative to the source root. Markdown, parent paths and repo prefixes are
unsupported here. Requirements, observations and Code Leads stay local.

## Trace saved warnings

The sync header separates ordinary unresolved links from failed aliases.
For example, `unresolved=8 alias=2 warnings=10` means ten stored warnings.
A context packet includes the same breakdown when there are warnings.
Imports of assets and of `target excluded` files are not in these totals.
Sync prints them as Notes instead. Each excluded target gets one Note with its
import count, such as
`Note: Source 1 excluded target @gen-a/client (3 imports, not indexed).`
The Note proves only that the file exists outside the index. Git may ignore it,
or it may be in an embedded Git repository. A target in a skipped build
folder still counts as `no local target`.
Two names imported by one file count as two imports. A source shows its
five most imported targets, then the number omitted. Private or unsafe target
names show together as `[withheld]`. To list every importer, run
`dokimos map unresolved --source 1 --files --details --reason "target excluded"`.
These counts cannot tell you how many imports succeeded.

When the map keeps more Pages than the source declares, or a browser run has
used a saved locator, sync adds a line such as `Stored totals: pages=6 (4
declared in indexed source) locators=9 (5 used in a browser)`. Extra Pages
usually come from earlier browser runs, saved findings or tests for a route that
no indexed source declares.

Sync lists file and definition counts for the first 20 sources in configuration
order. Count from 1. The warning list has its own limit. Up to 21 groups fit.
For 22 or more groups, sync shows 20 and gives visible and omitted totals for
each kind. Add the two **unresolved** numbers to check the header. Alias
failures have their own totals. The footer lists up to five affected sources and
gives a command for the first one.

```sh
dokimos map unresolved --source 1
dokimos map unresolved --source 1 --files
dokimos map unresolved --source 1 --files --details
dokimos map unresolved --source 1 --files --reason "no local target"
dokimos map unresolved --source 1 --files --reason "no local target" --after '<printed value>'
```

The first command lists all counts by extension, kind and reason. Add `--files`
to see relative filenames and warning counts. That list leaves out
`asset import` rows and says how many imports it left out. Add
`--reason "asset import"` to list them. Use an exact reason label in
quotes to narrow the list. To continue, repeat the printed command with every
option, including `--details` and `--reason`. Restart without `--after` if the
warnings changed. These commands read the saved map without refreshing or
opening source files.

Add `--details` to `--files` to list individual saved targets. For example,
`views/List.js -> store/Main#store` identifies the referring file, the
source-relative module and the name used for lookup. An alias can appear as
`@app/types#Status`. The name after `#` can be the local name for a default
import. A re-export can identify the intermediate module. Missing details
show as `target unavailable`. Sensitive names stay hidden. Include
`--details` again when continuing a page.

Counts represent stored warnings. Repeated uses of a target can share one
warning. An alias warning points to the file that used the alias, which can
be a file that forwards an export. A saved line can belong to the surrounding
function, so the file list omits line numbers.
The remaining row count includes both alias and unresolved file groups for
the selected reason across all extensions. Use the summary without `--files`
to count warnings by kind. Each page has at most 50 rows and 6,000 characters.
A `[withheld]` row groups
hidden files for that extension, kind and reason. It shows both warning and
file counts. Sensitive words, long numbers or hex strings, paths over 180
characters and characters such as spaces, brackets, parentheses, backslashes
and colons can hide a name. Unsafe paths or damaged records stop the lookup.

| Reason | Meaning |
| --- | --- |
| `unknown` | Dokimos could not classify the link, or the saved reason is missing or unrecognized. |
| `no local target` | No eligible file matched. Check the mapping and whether Git ignores an untracked target. |
| `target excluded` | An explicit alias target exists outside the index. Check whether Git ignores it, or whether it is in an embedded Git repository. Sync shows a Note for each target instead of a warning. |
| `asset import` | An eligible JSON, SVG or PNG file matched by name. The warning remains because the map indexes code. `--files` lists it only with `--reason "asset import"`. |
| `constructed default export unsupported` | The instance cannot be linked to a single local class. |
| `external re-export` | Following a local export led outside the locally resolved modules. |
| `nonliteral import` | The import path is calculated at runtime. |
| `GraphQL parse failure` | Dokimos could not parse the document. |
| `outside root` | The path would leave the configured source. |
| `multiple candidates` | More than one target matched. |
| `no matching export` | The module has definitions but lacks the requested export. |
| `no indexed definitions` | No indexed definitions were available for the lookup. |
| `exported but unindexed` | The export has no matching indexed definition. |
| `export cycle` | Following exports returned to a previous lookup. |
| `export limit` | Following exports reached the lookup limit. |
| `unsupported project config` | The project settings could not be resolved safely. |
| `ambiguous project` | Multiple project configurations could apply. |
| `API Contract has no mapped handler` | A request has no matching server method in the configured sources. |
| `ambiguous API handler` | Several server methods answer the same address. |
| `conflicting API schemas` | Copies of a schema describe the same operation differently. |
| `ambiguous service implementation` | Several classes could stand behind an injected interface. |
| `ambiguous test selector` | A test's selector matches several components. |
| `test selector matches no component` | No mapped component declares a test's test ID. |
| `Gap: file changed during sync. Sync again` | The saved entry matches the text read before the edit. |

## Source coverage and route history

Sync counts files it cannot index by extension. Documents, styles, images and
build scripts (`.mts`, `.cts`, `.mjs`, `.cjs` and `.sh`) appear in a Note.
Application languages Dokimos cannot read, such as `.py` and `.vue`, are Gaps.

An exact route match identifies a pattern. When it has one declaration,
impact and context show its source location when safe. The chain starts
with the declaration and local render links. A tentative shared page can
have its own permission wrapper. Its warnings apply to that path. Check
`trace` for more detail when output is shortened. A route match alone
cannot establish access or which conditional section was displayed.

Impact and Context follow resolved calls and event handlers to local helper
functions. A name match alone cannot establish a call. A general helper with
more than ten distinct callers stops the search and leaves a Gap. Components,
hooks, stores, API Contracts and C# services never stop it. Target that helper
or its file directly to see up to ten Pages by default and the count omitted.
The Context Packet can show fewer when its Page list fills up.

After the Pages, Impact lists example addresses, affected components with
their controls, API Contracts, input and access rules, Existing Tests to run,
Pages with no test found in source, and references left unresolved on those
paths. Each heading shows the full count. `impact --details -- <target>`
returns the report as JSON. An entry number from that report is a valid target
until the next sync.

For a shared input, look for the producer, the field passed to each
component and the expression that reads it. Trace follows up to six
components. A shared helper alone leaves a candidate. Use Trace on an
individual Page to see the binding or the first unresolved step.

For a frame, check the sender, parent and origin checks, state update and
Page together. Dokimos recognizes a shared local `*.config.json` route
table with a supported Vite origin definition. Initial state can also
come from a standalone Page load. That path alone cannot establish that
a shell sent the value. Neither path proves delivery in a running browser.

A conditional `component` property can give two possible destinations.
The saved location is the opening tag. A custom wrapper can supply a route
when it forwards the remaining properties to `Route` and renders the supplied
component in its `render` callback. Check any condition and possible redirect.
`observer` and `memo` identify wrappers without implying a permission check.

Use `impact -- /api/Views` to list a controller's actions, including actions
with absolute paths. Query an action's own path to narrow the list. A literal
request can match a plain parameter such as
`{id:guid}` or a version such as `v{version:apiVersion}`. A unique action must
match the HTTP method. Callers and the action share one **API Contract**, such
as `rest:PUT /api/views/{param}`, which is also a valid target. A store instance's `baseUrl` field can supply a path
from a local constant. The actual server remains unverified. An endpoint
lookup can show callers in standalone scripts even without a mapped page.
`trace` prefers a declared page when a page and endpoint share a path.

Both sync modes skip source files in folders named `dist`, `build`, `bin`,
`obj` or `.venv`. When there are any, sync prints
`Note: Source 1 skipped in build folders=4.` The count covers only files the map
could otherwise index. To map one of these files, move it to another folder.
In a Git repository, untracked ignored files do not count. The count checks at
most 10,000 source files per source in a Git repository, or 10,000 files and
folders outside Git. The Note adds `(partial count)` if the count stops there or
Dokimos cannot read a folder.

When Dokimos cannot read the address a Playwright test opens from the code, the
map cannot link that test to a route. Sync then prints
`Gap: Source 1 navigation URL not readable in ItemsPage.open=1.` for an imported
page object, or `navigation URL not readable in goto=1` for a direct
`page.goto()`. The address may be built at run time, or held where Dokimos does
not look, such as `this.baseUrl` or `process.env.BASE_URL`. The number counts
places in the test files, so a shared setup hook counts once. A direct `goto`
counts only on a page: `page`, a name ending in `.page`, or a name the test also
uses to select controls or has already opened a route with. Quoted addresses,
constants set to one and templates such as `${base}/items` are readable. An
object property such as `urls.items` is not. Nor is a constant imported from
another file, even when it holds a fixed address.

For a page object, Dokimos follows `new ItemsPage(page)`, or a name that every
assignment in the file sets to the same imported class. If a name could mean
another class or value, sync prints nothing. It also misses page objects from
Playwright fixtures, such as `async ({itemsPage}) =>`, classes imported through
a file that only re-exports them, object properties and awaited factory
functions. No Gap for a test therefore does not prove that its routes are linked.

Sync also prints `conditionally skipped tests=1` and
`unbound locators in ItemsPage=2`, which counts selectors in a page class. Each
kind lists up to 12 names per source, then a `not listed` line that counts the
other navigation calls or page classes and gives their total. Unsafe or private
names show as `[withheld]`.

Both sync modes skip `node_modules` without a count. Direct package imports
without a local mapping do not by themselves create missing local link warnings.
A local file that forwards a package export can produce `external re-export`,
even if another star export offers a local match. Installing the package does not
clear that warning. `reused` counts files hashed without another parse. A new local file or
changed project settings can still update links. Use `map sync --full` to
reparse all eligible inputs, rebuild missing indexes or retry Git history.
If a source file exceeds 32 MiB, sync stops and preserves the saved map.
Split the file or exclude it from the source folder before retrying.
If a Playwright route example became stale after deleting an unrelated file,
run `dokimos map sync --full` once to refresh the saved examples.

Sync and impact show **30-day File Changes**. A commit touching two reachable
files contributes two changes. Each starting point counts distinct files within
six links. A route with multiple starting points takes the highest result.
An unchanged sync can reuse the counts. A full sync can give a different count
when an older change leaves the 30-day window.

Check the UTC save time and Git history status. `available` means all log
queries succeeded and some returned entries. `empty` means all succeeded with
no entries. `partial` means some failed and `unavailable` means all failed.
A failed source contributes zero, which can lower counts and affect ordering.
Retry a full sync when history is available. Older maps or a change of plugin
version can show `history status not recorded` until the next recalculation.
`no sources` means no repositories were configured.

The map scans TS, TSX, JS, JSX, C#, GraphQL and GQL. Java and Markdown are
outside this scan. A zero file count means no eligible files were indexed. Git
discovery includes tracked and visible untracked files. Both Git and the
fallback walk skip build output folders such as dist, build, bin and obj. A
generated folder is eligible under the same rules. Zero nodes can still mean a
file supplied test controls or can support a citation. A model file with zero
definitions can still support a citation. Check `knowledge_gaps` for rejected
records. Sync lists up to five reasons. After an edit, check the cited line and
update the digest before syncing again.

## Personal review

1. Configure each input and run `dokimos map sync`. Settings (`setting`) and
   contracts (`contract`) are declarations. They need no approval and can
   never promote themselves to requirements.
2. Only with explicit authorization, submit a proposal using
   `dokimos knowledge record -- web/criteria/R1.json`. Use `requirement` for
   a documented rule, `observation` with a `build` for a scoped run or `link`
   for a Code Lead pinned to indexed code. Save the returned review digest.
3. For a requirement or observation, the human owner checks the exact input,
   source, interpretation, role, scope and version personally. Only that person
   may add a matching digest on its own line in
   `~/.local/share/dokimos/knowledge.allow`. Use a private directory (0700)
   and file (0600). This is a same-account review procedure. Anyone with
   control of your account can change your approvals.
4. Run `dokimos map sync` again. A Code Lead needs no grant and remains
   unverified. A missing or unsafe approval list hides reviewed records.
   Remove a digest to revoke it immediately. Re-submit and review changed
   proposals. Remove an input from configuration and sync to stop publishing it.
   The original files remain yours.

## Local schemas

Sync looks for `openapi` and `swagger` files with a `.json`, `.yaml` or
`.yml` extension under each configured source. For a different filename,
add `openapi_files = ["contracts/orders.yaml"]` under the corresponding
`[[repos]]` entry. Use a regular file up to 2 MiB that the normal source
listing includes. Keep each document self-contained. Sync follows up to
32 internal references, refuses external ones and never contacts a server.

Use `dokimos context /orders --inventory` to inspect field bounds, allowed
values and expected status codes linked to a Page. Trace shows gaps when
a reference cannot be resolved. For Zod, check the static object schema
and its use by the form or handler. A Candidate Rule can help with a test
idea. Check the intended result separately and get approval for any
Live Effect. Run `dokimos plans check <name>` after the schema changes.

## Supported scope and costs

The index covers selected TS/JS functions, direct JSX events and renders, simple
setters, branch conditions, literal setting accessors and literal HTTP requests,
plus supported C# actions, validators and GraphQL relationships. It recognizes
literal keys in `readSetting`, `getSetting`, `settings.get`, `useFeatureFlag`,
`useFlag` and `hasPermission`. It finds writes via `writeSetting`, `setSetting`
and `settings.set`. Constraints also come from JSX `disabled`, `readOnly` and
`hidden`, role comparisons and helpers, permission calls such as `can(...)`,
`required`, `minLength` and `maxLength` fields, `register` rules, Zod rules, C#
DataAnnotations, `.Must()`/`.When()` and conditions that throw or return
`Forbid()` or `BadRequest()`. A quoted value shows only when it reads like an
identifier and names a role, permission or state: beside a field such as `role`,
`status` or `plan` (`role !== "admin"`), or inside a permission call or
`[Authorize]`. Values that look like hostnames and all other quoted values show
as `?`. It does not run source or interpret arbitrary prose, callbacks,
reflection, SQL, deployment configuration or external services. Sync resolves
local imports within each configured root. Keep the app, its shared sources and
its project configs together. Alias mappings come from the nearest applicable
tsconfig.json or jsconfig.json. `trace --setting` searches application settings.
Dokimos has no separate alias override. For example, a project may have this
mapping at its root.

```json
{"compilerOptions":{"paths":{"ui/*":["src/ui/*"]}}}
```

Here `ui/Card` can resolve to `src/ui/Card.tsx`. When Git lists source
files it excludes ignored, untracked files even if the alias matches and
the file exists. A generated folder name alone does not exclude a file.
Check the active config, the path within that root and the file's tracking
status before changing anything. An indexed file can also lack an indexed
definition. For an explicit alias, Dokimos checks whether a JS or TS file or a
folder's index file exists outside the index, without reading the excluded
content. The mapping needs no file extension, so `./generated/*` and
`./generated/*.ts` give the same Note.

Exported abstract classes and constants initialized by an array, object, call,
class expression or constructor can supply import links. This includes
`const events = new Emitter(); export default events;` and TypeScript
assertions. An imported value can still have an unresolved call in a trace.
Named TypeScript enum exports and direct default instances such as
`export default new MainStore()` with one local class supply import links only.
These links do not prove a render, method call or state change.

The reader supports local inheritance and project references among visible
tsconfig and jsconfig JSON files, comments, trailing commas, baseUrl and exact
or single-wildcard paths. Config files over 256 KiB, package configs, links,
conflicting owners and cross-root paths can leave gaps. Dokimos never runs
bundler configuration. Re-export lookup stops after eight hops or 64 module and
name pairs. A failed explicit mapping prevents guesses by name. A bare package
such as `reactstrap` cannot supply an application component by name.
Unconfigured package paths containing a slash can give a tentative match to an
exported definition in a same-named sibling file. Unbound tags and member calls
can also give tentative matches within the source. Symbol lookups ignore case
unless a helper shares the name and one spelling matches exactly. For example,
`Status` finds the component even when a separate helper is called `status`. The
map marks competing definitions and shows their locations when safe. Use
`impact -- 'web:src/Item.ts'` to narrow the search to one file.

Static imports and literal dynamic imports such as `import("./Schema")`
can match a JSON file after code lookup fails. SVG paths can include `?raw`.
Sync checks eligible asset names only.
It skips ignored, untracked targets when Git supplies the file list.

For literal lazy imports, check the actual default export. A permission wrapper
is a tentative path. The map cannot establish access. Unsupported render syntax
may hide a real dependency. GraphQL traces follow supported gql templates,
direct documents and generated hooks. A spread can lead to a local or imported
fragment. Query and mutation markers and unambiguous AddType registration help
select C# candidates. They cannot prove that a field is exposed. Inspect
competing definitions and missing inputs before relying on a result. Dynamic
dispatch and complex state changes may need manual checks. Only simple direct
bounds and opposing access rules are compared automatically. Treat unsupported
expressions as gaps. Always compare reviewed intent against the actual code.

After upgrading, run `dokimos map sync` once to refresh an older Source Map.
This rebuilds route links and field rules even when the application files
haven't changed. Saved browser locators and unchanged approvals carry over.
Later syncs reuse unchanged files, though shared indexes and Page counts can
still require a pass over the whole map.

Until the refresh, `find`, `trace` and direct `impact` stop without scanning
source files. Context preparation can refresh an authorized Workspace. If that
fails, it labels compatible results as historical and withholds incompatible
results. For a missing derived index use `dokimos map sync --full`.
Keep a compatible settings backup for older clients.
See [the storage decision](adr/0003-local-knowledge.md).

To check lookup limits and the reuse of saved evidence, run
`npm test -- tests/lookup-knowledge.test.ts tests/sync-knowledge.test.ts`
in a development checkout. Use the Wayline evaluation for the full
installed workflow. A lookup time measures local execution only.
Report model time and output size separately.
