# 12. Index TypeScript in-process with ast-grep, not the TypeScript compiler

Status: Accepted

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
