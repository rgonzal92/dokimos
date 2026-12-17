# 1. Keep browser state in the plugin connection

Accepted

## Context

Testing one page can require several actions across a dialog and nested frames. Reopening the page loses that state. Source indexing and ticket reads need to work even when a browser is unavailable.

## Decision

Claude Code starts `dokimos mcp` over standard input and output. It keeps one browser session for `browser_act`, `browser_snapshot` and `browser_reset`. Closing the connection closes the session. This removes the need for a separate socket service.

Direct commands read tickets, map code and store findings. They share a local SQLite database with the browser. A human signs in through the installed browser. Passive listeners let the browser handle redirects, cookies and network requests without a proxy.

One agent uses the source map to plan checks and evaluates observed results against acceptance criteria. A static JSX prediction cannot establish what the user actually saw. Each pass or failure needs a screenshot and an error summary.

## Consequences

Saved controls reduce repeated page inspection. Dynamic references may still require a scoped snapshot or a targeted source read. The application workspace owns configuration and evidence. Keep these private. Any feedback sent to the plugin builder requires manual review and redaction.

## Amendment (2026-12-17)

`dokimos mcp` also exposes one strictly read-only `map_query` tool (`find`, `trace`, `impact`, `unresolved`) over the existing stdio connection so warm lookup queries avoid repeated Python and launcher startup overhead. `map_query` reads saved map data exclusively through bounded `db.snapshot()` connections on a worker thread, never mutates `state.db`, and never launches Playwright (which remains lazy until a `browser_*` call arrives). Direct CLI commands remain the canonical offline and terminal interface with identical output.
