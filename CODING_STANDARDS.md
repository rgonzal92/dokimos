# Coding standards

For TypeScript use Node.js 24 LTS and install the locked tools with
`npm ci --ignore-scripts`. Run `npm run check` and `npm test`. After changing
the Guard run `npm run build:guard` and include the regenerated bundle.
Keep SQL inside `src/store/` and tests on public interfaces.

Run `scripts/check-env` from the checkout before development. It verifies
the checkout, Node, the locked tools, the SQLite binding and the browser.
Regenerate the isolated reader bundles with `npm run build:readers` when
their inputs change. The shipped assets must match a clean build.

Reviewers apply the judgement calls below. Automated checks cover the
lock, version, public files, layer boundaries, Biome, strict types,
dead code, duplication, weak tests, comments, patching and size budgets.
Keep functions within 40 code lines, 10 branches and 6 parameters.
Keep modules within 500 lines. See `scripts/measure.ts` and
`scripts/check-budgets.ts`. The two developer hook configurations call
the same Node tools.

Paths below are relative to `src/` unless they begin with `tests/`.
Use `GLOSSARY.md` terms and consult `docs/adr/` before changing a decision.

## Design

1. **Keep each package's interface narrow.**
   - A package exports a small set of names from `index.ts` and keeps its
     logic in `_private` modules.
   - Add an export only when a caller outside the package needs it.
   - Don't add pass-through wrappers.
   - Make a module public only when it is a seam with its own contract, such as
     the Shared Browser `protocol`, `registry` and `owner` modules. A test that
     needs a private module is not reason enough.
   - Examples: `browser/hosts/index.ts`, `codemap/trace/index.ts`.

2. **Define each rule or pattern once, in the lowest layer that needs it.**
   - Never copy a rule into a second layer.
   - Examples: file safety in `core/files.ts`, text cleaning in
     `core/sanitize.ts`, and the single snapshot ID pattern (commit c33d578).

3. **Inject the clock, sleep, subprocess and browser port.**
   - Code that waits, reads time, runs a process or talks to Chrome takes the
     collaborator as a parameter with a real default.
   - Tests pass a fake instead of patching modules.
   - Examples: `BrowserPort` in `surface/_protocol.ts`, `Runner` in
     `core/remote.ts`.

4. **Keep lookups read-only and startup light.**
   - A Map Lookup never starts a browser and reads the Source Map through
     the isolated worker in `store/read-process.ts`. Its only write is best-effort integer usage
     counters in the private sidecar described by ADR-0003.
   - Import heavy modules inside the function that needs them.
   - Load Playwright only in the browser package when a browser call arrives.
   - The Guard must start fast under Node.js (ADR-0008).

5. **Rebuild derived data when extraction changes.**
   - When a change alters what a sync derives, raise `EXTRACTION_REVISION` in
     `store/codemap/types.ts`.
   - Never repair derived data by deleting the database (ADR-0003).

6. **Prefer deleting code to raising the line budget.**
   - A change that grows production code should look for dead or write-only code
     to remove first (ADR-0011).

## Safety

7. **Treat untrusted text as data.**
   - Ticket, page, source and argument text reaches the agent only through
     `fence`, `shown` or `mask` in `core/sanitize.ts`.
   - Error hints name only our own schema fields and never echo input.

8. **Read private and user-chosen files only through the file helpers.**
   - Use `openRegular`, `safeFile` or `readRegular` in `core/files.ts`,
     always with a size limit.
   - Keep approvals and personal data in `personalStorage()`, never in the
     project folder (ADR-0006).

9. **Every Live Effect needs an approval path.**
   - New browser behavior that can save, send, delete or command equipment must
     go through the existing approval and Standing Approval checks (ADR-0005).
   - Never infer the effect from a button label.

10. **Give each suppression a reason reviewers can verify.**
    - State why the exception is safe and when to revisit it. Cite the
      enforcing test or ADR for a comment that states a rule.

## Output for agents and users

11. **Bound every output, walk, query and wait, and say when a result is
    partial.**
    - Each new read path has a cap on lines, characters, hops, rows or time.
    - Hitting the cap returns a partial result with a Gap or a Cursor, never a
      silent cut or an unbounded result.
    - Examples: `capLines`, `snapshot()`.

12. **Spend agent tokens deliberately.**
    - Omit empty fields, print repeated data once (ADR-0004), and keep reference
      material in skills or docs rather than in tool definitions.

13. **Write user-facing errors in plain words.**
    - Say what happened and what to run next.
    - No tracebacks, raw exception text or internal paths.
    - A recoverable failure stops its Test Case, not the run.

14. **Keep skill text terse and imperative.**
    - Use glossary terms with their capitals, such as Live Effect and Intent
      Locator.
    - Keep each rule in one skill or doc, and link to it from the others.
    - Test skill structure, permissions, guide links, commands and runnable
      examples in `tests/e2e-workflow.test.ts`. Leave sentence wording and
      phrase order to review.

## Tests

15. **Test through public interfaces.**
    - Tests call a package's exports and inject fakes.
    - They do not import `_private` modules or assert on internal state.
    - Example: the recording `BrowserPort` fake in `tests/mcp.test.ts`.

16. **Keep tests isolated and synthetic.**
    - Use `example.test` hosts, synthetic loopback services and temporary
      Workspaces.
    - Never read or write real personal storage.
    - Add a regression test with every bug fix.

17. **Write a test only for behavior that could break.**
    - Name the bug the test catches. If you cannot, the test is not needed.
    - Cover a boundary, failure or edge case that existing tests miss. Never add
      a test only to raise coverage.
    - Check the observable result, not that a call happened.
    - Merge near-copies into one `test.each` with a case per input.

18. **Interrupt code that saves results.**
    - When a change adds or moves an `await`, thread, read or write in code that
      saves results or the Source Map, test an interruption at that point.
    - Cancel between the work and its save: the result and any safety stop must
      still be recorded.
    - Commit from a second connection between related reads: the save must
      notice the change and stop.
    - Examples: the cancellation cases in `tests/browser-host-lifecycle.test.ts` and the
      two-connection case in `tests/sync.test.ts`.
