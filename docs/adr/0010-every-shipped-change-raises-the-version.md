# 10. Every shipped change raises the version, and only verified installs run

Status: Accepted

Dokimos installs from a marketplace into a cache, so the version and build hash
are the only way to tell which code is running. `scripts/check-release.ts` fails
any change to a shipped path (`src`, `dist`, `skills`, `hooks`, the launcher, the lock
and the manifests) unless the version goes up, and requires all version files to
agree. One bump script writes them together.

The launcher runs only a plugin environment that matches a data-only receipt
tied to the approved lock and installed files. Setup uses npm in a
private directory after the user approves.

## Considered options

- An automatic package install on every start: rejected as slow, and because it installs without
  approval.
- Trusting the cached install: rejected, because a damaged or stale cache would
  run silently.

## Consequences

Even a wording change in a skill needs a release commit.

## Amendment on first connection

Claude Code starts the server from `.mcp.json` before setup. It remembers a
failed start, so installing the approved packages used to require a manual
reconnect before the first browser check.

Only `mcp` can start a standard-library listener without a verified receipt.
It installs nothing and writes nothing to plugin data or the Workspace. It
handles initialization, ping and discovery with the same four hand-written
tool schemas as the worker (ADR-0014). Until setup succeeds, only the Info-only
Check is available. It reports the build and `runtime=not_installed`.

On a tool call, check the receipt again. Once verified, import the installed
dispatcher from its exact build directory. Keep it on that connection and
close it on disconnect. A lost browser session requires a new connection.

Installing at startup or in a `SessionStart` hook would bypass approval and
risk a startup timeout. A setup-only tool followed by tools/list_changed
would depend on Claude Code refreshing its cached tool list over stdio.

## Node release and installation

Keep the plugin manifest, both npm root versions in the lock, package
manifest and `src/version.ts` synchronized. Include the SQL migrations,
compiled readers, Guard bundle and grammar in the build fingerprint.

For Node setup, require explicit approval of the lock digest. Install
production dependencies into a private staging directory with
`npm ci --ignore-scripts --omit=dev`. Use the bundled Linux prebuild in
better-sqlite3 13.2.0. Verify its platform-specific SHA-256 before loading
it. An incomplete install cannot publish a ready runtime.

## Browser runtime (0.2.2)

Pin playwright-core 1.66.1, axe-core 4.14.1 and the MCP SDK 1.32.3
in the production lock. Include the scanner notice in the shipped
inventory. Bare Node
can report the installed plugin build before setup. Verify the runtime
receipt and build before importing installed dependencies.

## Cutover in 0.2.3

Reject tracked files for the retired runtime. Compare the tested source
tree and version to the exact base. Accept the former template link only
at the historical base. Current releases ship a regular template.
Keep the data and project directory arguments in the launcher, and
select the verified installation by build hash and CPU architecture.
