# Coding standards

For TypeScript use Node.js 24 LTS and install the locked tools with
`npm ci --ignore-scripts`. Run `npm run check` and `npm test`. After changing
the Guard run `npm run build:guard` and include the regenerated bundle.
Keep SQL inside `src/store/` and tests on public interfaces.

Before development, run `scripts/check-env` from the checkout. It checks `.venv`
or `UV_PROJECT_ENVIRONMENT`, the locked dependencies, development tools, system
browser and the checkout loaded by tests, child processes and the installed
Dokimos command. It installs nothing and leaves the environment alone. For a new
checkout with no environment, run `uv sync --locked` first. If another checkout
owns the environment, set `UV_PROJECT_ENVIRONMENT` to a new directory before
syncing.

Reviewers apply these during code review. They are judgement calls only. These
are already checked automatically, so they are not repeated here:

- `scripts/check`: ruff, mypy strict, Pyright standard, copied blocks of 8 or more lines (pylint),
  the lock and the release check.
- The layer boundaries, the line budget, the public-file checks, a reason on
  every `noqa` and `type: ignore`, and the cap on patching in tests, all in
  `tests/test_core_and_budgets.py`.
- The Claude Code hooks in `.claude/settings.json`: ruff on each edited Python
  file, the quick checks before an agent finishes, and your approval before any
  `*_LIMIT` or `*_BUDGET` in `tests/` goes up.
- Small code: functions of at most 40 code lines, 10 branches and 6 parameters,
  and modules of at most 500 lines (`tests/size_budget.py`). The list of
  frozen exceptions, `tests/size_baseline.json`, is empty.
- No dead code (vulture), in `tests/test_core_and_budgets.py`.
- Every test checks something: no test without an assertion, with only
  `is not None` or `isinstance` checks, or with only mock-call checks
  (`tests/weak_tests.py`), and `pytest.raises` names its message (ruff `PT011`).
- New production comments neither excuse a shortcut nor state an uncited rule
  (`tests/comment_rules.py`), cited tests and ADRs exist, and the comment count
  cannot grow (`COMMENT_LIMIT`).
- The tool-definition budgets in `tests/test_mcp_server.py`.
- The skill rules in `tests/test_e2e_workflow.py`.
- The schema hash in `store/db.py`.

Paths below are under `lib/dokimos/` unless they start with `tests/`. Use the
terms in `GLOSSARY.md`, and check `docs/adr/` before changing a recorded
decision.

## Design

1. **Keep each package's interface narrow.**
   - A package exports a small set of names from `__init__.py` and keeps its
     logic in `_private` modules.
   - Add an export only when a caller outside the package needs it.
   - Don't add pass-through wrappers.
   - Make a module public only when it is a seam with its own contract, such as
     the Shared Browser `protocol`, `registry` and `owner` modules. A test that
     needs a private module is not reason enough.
   - Examples: `browser/shared/__init__.py`, `codemap/trace/__init__.py`.

2. **Define each rule or pattern once, in the lowest layer that needs it.**
   - Never copy a rule into a second layer.
   - Examples: file safety in `core/files.py`, text cleaning in
     `core/sanitize.py`, and the single snapshot ID pattern (commit c33d578).

3. **Inject the clock, sleep, subprocess and browser port.**
   - Code that waits, reads time, runs a process or talks to Chrome takes the
     collaborator as a parameter with a real default.
   - Tests pass a fake instead of patching modules.
   - Examples: `BrowserPort` in `browser/connection.py`, `Runner` in
     `jira/client.py`, `Budget` in `codemap/trace/_format.py`.

4. **Keep lookups read-only and startup light.**
   - A Map Lookup never starts a browser and reads the Source Map through
     `store/db.py` `snapshot()`. Its only write is best-effort integer usage
     counters in the private sidecar described by ADR-0003.
   - Import heavy modules inside the function that needs them.
   - `test_playwright_loads_only_in_the_browser_package` checks where Playwright
     may load. The MCP server launches no browser until a browser call.
   - The Guard must start fast under Node.js (ADR-0008).

5. **Rebuild derived data when extraction changes.**
   - When a change alters what a sync derives, raise `EXTRACTION_REVISION` in
     `codemap/sync.py` or `REVISION` in `store/codemap_store/_evidence.py`.
   - Never repair derived data by deleting the database (ADR-0003).

6. **Prefer deleting code to raising the line budget.**
   - A change that grows production code should look for dead or write-only code
     to remove first (ADR-0011).
   - When frozen code gets smaller, run `python tests/size_budget.py --shrink`
     so it cannot grow back.

## Safety

7. **Treat untrusted text as data.**
   - Ticket, page, source and argument text reaches the agent only through
     `fence`, `shown` or `mask` in `core/sanitize.py`.
   - Error hints name only our own schema fields and never echo input.
   - Example: `_argument_error` in `surface/mcp_server.py`.

8. **Read private and user-chosen files only through the file helpers.**
   - Use `regular_file`, `safe_file` or `read_regular` in `core/files.py`,
     always with a size limit.
   - Keep approvals and personal data in `personal_storage()`, never in the
     project folder (ADR-0006).

9. **Every Live Effect needs an approval path.**
   - New browser behavior that can save, send, delete or command equipment must
     go through the existing approval and Standing Approval checks (ADR-0005).
   - Never infer the effect from a button label.

10. **Give every `shortcut:` comment a reason, and make `noqa` and
    `type: ignore` reasons true.**
    - State why the case is safe or when to upgrade. A test checks that the
      reason exists; review checks it holds.
    - A comment that states a rule ("never", "always") cites the test or ADR
      that enforces it: `# Never X (test_y)`. Rules nothing enforces go stale
      and mislead the next agent.
    - Example: the `subprocess.Popen` call in `surface/pdf_check.py`.

## Output for agents and users

11. **Bound every output, walk, query and wait, and say when a result is
    partial.**
    - Each new read path has a cap on lines, characters, hops, rows or time.
    - Hitting the cap returns a partial result with a Gap or a Cursor, never a
      silent cut or an unbounded result.
    - Examples: `cap_lines`, `db.snapshot(seconds=...)`, `Budget`.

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
      examples in `tests/test_e2e_workflow.py`. Leave sentence wording and
      phrase order to review.

## Tests

15. **Test through public interfaces.**
    - Tests call a package's exports and inject fakes.
    - They do not import `_private` modules or assert on internal state.
    - Example: the recording `BrowserPort` fake in `tests/test_mcp_server.py`.

16. **Keep tests isolated and synthetic.**
    - Use `example.test` hosts, `tests/synthetic_app.py` and temporary
      Workspaces.
    - Never read or write real personal storage.
    - Add a regression test with every bug fix.

17. **Write a test only for behavior that could break.**
    - Name the bug the test catches. If you cannot, the test is not needed.
    - Cover a boundary, failure or edge case that existing tests miss. Never add
      a test only to raise coverage.
    - Check the observable result, not that a call happened.
    - Merge near-copies into one `parametrize` with a case per input.

18. **Interrupt code that saves results.**
    - When a change adds or moves an `await`, thread, read or write in code that
      saves results or the Source Map, test an interruption at that point.
    - Cancel between the work and its save: the result and any safety stop must
      still be recorded.
    - Commit from a second connection between related reads: the save must
      notice the change and stop.
    - Examples: the cancellation cases in `tests/test_execute_batch.py` and the
      two-connection case in `tests/test_codemap_sync.py`.
