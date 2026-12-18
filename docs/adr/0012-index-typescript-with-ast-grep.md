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
