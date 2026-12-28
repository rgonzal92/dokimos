# 12. Index TypeScript in-process with ast-grep, not the TypeScript compiler

Status: Superseded for the TypeScript Source Map in 0.2.1. The earlier extractor was retired in 0.2.3.

The Source Map parses TS, TSX, JS, JSX and C# with `ast-grep-py`, a locked
wheel, and resolves modules, aliases and tsconfig paths with its own code. It
needs no Node.js, compiler or language service on the user's machine, starts
quickly and fits the line budget (ADR-0011). Impact walks are bounded instead of
resolved fully.

## Considered options

- `tsc` or the TypeScript language service: more exact types and references, but
  needs Node.js and a project install, and is much slower to start.
- `tree-sitter`: only worth adopting after a benchmark shows a quality or cost
  gain, and only with a user-approved install.

## Consequences

The map follows names and syntax, not checked types. What it cannot resolve
shows up as a Gap rather than a guessed link. ADR-0003 already rules out
installing a compiler without a measured problem.

## Existing test evidence

A route, filename or test title is a lead. A planning claim that would
lower priority needs the current indexed file in the configured workspace,
its declaration, and an exact assertion at the cited line. Check each
file once per preview. Reject stale files and changed mapped helpers.
Select conservatively if a citation is ambiguous, hidden or unsupported.
The planner still has to inspect what the assertion means and which parts
of the journey it establishes. Static inspection gives no live verdict.

Store declaration locations in the existing rebuildable test metadata.
Old previews retain their counts and gain locations on refresh. Discovery
uses saved data and never executes the tests.

Store a short redacted summary of each linked test's assertions beside its
declaration, and show it with Existing Tests. It covers matcher calls that
always run, including those in `test.step` blocks. A summary helps choose
which test to read. It is still a lead, so a citation needs the current file.

A page object method can open a Page by clicking a link instead of loading an
address. Link the test to that Page when the method always clicks one link and
source links with that exact text all open the same mapped Page. Without a
source link, use the only mapped Page with that text as its `h1`. Any other
label links nothing. Controls used after such a click stay unlinked.

## Replacement decision in 0.2.1

Use the TypeScript 6.0.3 compiler interface to bind references to declarations
through imports, aliases and re-exports. An in-memory host supports isolated
snippets with no installed dependencies. Resolve package exports and module
conditions with oxc-resolver and accept results only within the indexed
inputs. Parse GraphQL documents with the GraphQL parser. A sync executes
neither the application nor its tests.

The old name-based traversal connected unrelated Pages to components with
shared helpers. In the Wayline evaluation it suggested five extra Pages
for DeviceDetails. Compiler bindings narrow the matches to the three Pages
that actually render that component. Loading a compiler increases the cost
of a refresh. Keep it outside the read-only lookup process.

Use ast-grep with the pinned C# grammar for standalone sources. Check the
platform-specific native library and grammar before loading either file.
An optional local index.scip can supply additional cross-file references.
The analyzer never launches .NET. Preserve the Existing Test citation
rules above and the lookup limits in ADR-0003.

## Page Object hints in 0.2.6

Retain resolved Page Object class names alongside direct visits to a Page.
They can suggest refactoring a Playwright Draft. The export does not infer
constructor arguments, method calls or assertions from those names.

## Tests as linked entries in 0.2.13

Save each Playwright test as an entry in the Source Map with its file, line,
masked title and assertion summary. Link it to the Pages it opens, the
components whose controls it uses and the API Contracts it waits for or
mocks. These links replace the test lists kept in metadata, so a change can
be followed back to the tests that reach it.

Read navigation in the test, every enclosing `beforeEach`, helpers, Page
Objects and fixtures added with `test.extend`. Resolve constants imported from
another file. An unknown value can stand for one whole path segment, such as a
record ID. A partly unknown segment links nothing.

On a visited Page, a selector links when one component on that Page declares
it. When source shows no Page at all, link only a test ID, element ID or exact
role and name that one component in the whole map declares. Record repeated
selectors and test IDs that match nothing. Such a link says which component a
test uses. It cannot support a claim that the test covers a Page.

A wait or mock links only to an API Contract the application already has. It
never creates one. Without a method, every method on that address matches.
