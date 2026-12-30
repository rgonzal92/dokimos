# 8. Enforce read-only Jira and safe shell use with a hook, not prompts

> Ticket reads are stateless. Longer documents and comment lists use the returned snapshot and page controls. Older discussion of session files and manual expiry is historical.

Status: Accepted

Skills say never to write to Jira, but a prompt rule alone can be ignored or
overridden by ticket text. A PreToolUse hook, the Guard, checks shell commands,
file edits and Jira or Atlassian MCP tools before they run. It denies Jira tools
other than get, search and list, allows only read `acli jira` commands, denies
`rm -rf` of home or root, and asks before force push, hard reset and edits to
the project settings. The Dokimos Jira client can check sign-in, view a ticket,
list comments and list attachment metadata.

The Guard runs under Node.js 24 with a 5-second timeout,
outside the plugin environment, so it works before setup and cannot be changed
by installed packages. It must stay small and import little, because it runs
before every matched call.

## Considered options

- Jira REST or the Atlassian MCP server for writes: rejected; Dokimos only reads
  tickets.
- A fuller shell parser: rejected for startup time and size. The regex parser is
  a safety net, not a sandbox.

## Amendment on linked issues and media

Keep each investigation tied to one question and the original Jira site.
Follow only keys selected from structured links within two hops. Reuse
private results within that investigation, including denied reads. Store
unread text and link keys in a private file per workspace under ADR-0006.
Use `--done` to clear them when the question is settled. After 15 minutes
the continuation expires and the next lookup clears the stored text.
Recheck current approved criteria separately under ADR-0015.
A linked project's criteria need their own approval.

A separate personal grant uses the ADR-0015 format with `attachments` as
the source. It allows checking metadata for one named attachment at a time.
Verify the issue, site and membership before listing metadata. Never print
an access URL. The installed acli provides a list and the Guard denies the
alternative content reader. Keep the question open and ask for the smallest
useful observation. Do not add credentials, download files or change the
Guard. Media cannot authorize an action, define an expected result or
establish a live verdict.

## Amendment on safe Dokimos allowlist and `dokimos plans` (2026-12-22)

Under Claude Code's default permission mode, every `scripts/dokimos` shell call
and every Dokimos MCP tool call previously paused for user confirmation, even
though the Guard already inspected Bash calls. A live default-mode probe on
Claude Code `2.1.356` confirmed that a plugin `PreToolUse` hook returning
`"permissionDecision": "allow"` auto-approves both matched Bash launcher calls
and plugin MCP tools (`mcp__plugin_dokimos_dokimos__*`) while preserving
`deny`, `ask`, and default prompts for unmatched calls.

The bundled Guard resolves the plugin root from its own location. It applies
the following checks in order and stops on inspection failure.

1. **Tier 1 (`deny`)** and **Tier 2 (`ask`)** always run first across Jira/Atlassian
   MCP tools, file edits, and Bash commands (including unconditional `normpath`
   checks for `..` traversal, GNU `cp`/`mv`/`install`/`rsync`/`ln` `-t` and
   trailing-flag targets, and safe handling of non-string `command` inputs).
2. **Tier 3 (`allow`)** runs only when Tiers 1 and 2 find zero matches:
   - Exact allowlist of the four Dokimos MCP tools under
     `mcp__plugin_dokimos_dokimos__` (`browser_snapshot`, `map_query`,
     `browser_act`, `browser_reset`).
   - Single-command calls to the plugin's verified `scripts/dokimos` launcher
     with no unquoted shell metacharacters or double-quoted `$`/backtick
     expansion, `project_dir` resolving to `cwd`, absolute `data_dir` outside
     `project_dir`, and only safe operational subcommands (`report`, `context`,
     `ticket`, `find`, `trace`, `impact`, `doctor`, `finding`, `plans`,
     `map sync`, `map unresolved`, `auth status`, `auth status --live`).
   - High-trust or interactive commands (`--check`, `--install`, `init`,
     `auth login`, `browser release`, `knowledge`, `pdf-check`, `debrief-check`,
     and unknown subcommands) are never auto-allowed.

`dokimos plans` replaces raw `stat`/`ls` directory probes in `/dokimos:run` and
plan authoring with one verified `O_NOFOLLOW`/`O_DIRECTORY` launcher command
that checks `.dokimos` and `.dokimos/plans`, optionally initializes
`.dokimos/plans` (mode 0700), lists up to the 5 newest regular `.md` plans, or
validates one direct child path.

## Amendment on reading guides and configured source (2026-12-23)

Each run reads Dokimos guides and a few cited source lines, and every read
outside the Workspace paused for confirmation. The Guard now also inspects
`Read`. Tiers 1 and 2 still run first. A `Read` is allowed only for a regular
file, addressed by its direct path, in one of two places:

- **Guides:** `.md` files under `skills/` and `docs/` of the installed plugin,
  located from the bundled Guard's own path and never from environment variables.
- **Source:** the file types the Source Map indexes (`.ts`, `.tsx`, `.js`,
  `.jsx`, `.cs`, `.graphql`, `.gql`) under a `[[repos]]` root in the Workspace
  settings.

Every other `Read` gets no decision, so Claude Code's own rules and prompts
apply. That covers:

- a relative path, `..`, a doubled slash, any link below the root, a second hard
  link, a folder, a pipe or a missing file
- any name that starts with a dot, which covers `.dokimos/`, `.env`, `.git` and
  personal storage under `~/.local`
- any name that suggests a credential, secret, token, key, password, private
  data, environment or `.allow` file, in any case. For source this covers the
  whole path.
- a root that is or contains the home folder, is a system folder or passes
  through a link
- settings that are missing, linked, malformed, unreadable or over 64 KiB

The settings therefore decide what is readable, and the agent can propose an
edit to them. The Guard asks before a recognized edit to them, now also when
the path goes through a link. The limits above still hold if the settings are
widened, so no root can open dotfiles, personal storage or other file types.

This does not cover a repository that arrives with its own
`.dokimos/config.toml`, a shell command that hides the path it writes, or a file
swapped between the check and the read. A widened root can then expose source
files in another project folder. Review `[[repos]]` before working in a
Workspace someone else prepared.

The HTTP host list comes from the same settings reader. It now ignores linked or
oversized settings too, so writes to the hosts they list ask.

Following links costs file lookups, and a hook that passes its timeout blocks
nothing. One command therefore gets a fixed amount of path work. Past it, or
past a `cd` folder of 4096 characters, the Guard asks. Tier 1 needs no path
lookup and still denies.

Considered and rejected: allowing every file type under a source root, because
settings files such as `appsettings.json` hold credentials under ordinary names.

The unit tests cover each boundary. Check a release once in Claude Code's
default permission mode: a guide and a source file in a sibling root open
without a prompt, while a `.env` in that root still prompts. Claude Code reads
files inside the Workspace without asking, with or without the Guard.

## Amendment on read-only GitLab versions

The Guard denies recognized mutating and credential-related glab requests
before considering any allow rule. Release list and view and the specific
read-only deployments and releases API paths receive no restriction from
the Guard. Other read-shaped glab commands prompt. The Guard remains a
safety net for shell tools. Dokimos obtains versions through the fixed GET
client described in [ADR-0019](0019-read-gitlab-versions-at-run-start.md).

## Amendment on shipped plugin source inspection

After Tiers 1 and 2, the Guard can allow direct regular-file reads under
`src/`, `hooks/`, `skills/`, `docs/`, and `scripts/`, plus
`GLOSSARY.md` and `.claude-plugin/plugin.json`. The hook's own location
sets the plugin root. The reviewed name `scripts/check-env` remains readable despite containing `env`. The existing configured source Read rules still apply outside it.

Grep can search a verified file or directory. Glob requires a verified
directory and a relative pattern. The Guard scans a bounded directory tree
before allowing either recursive search. It leaves the permission decision
to Claude Code if the path or its search tree contains links, private names,
special files or hidden paths, or if the tree exceeds the scan bound.
Non-plugin searches receive no decision. These are preflight checks, so
they share the existing limit on paths changed between check and use.

## Amendment on searches in configured repositories

Reviewing a route often requires searching a sibling repository, reading
its JSON manifest and comparing the markup with a Markdown specification.
Each search and each of those reads could pause for permission.

After the deny and ask checks, the Guard can allow Read and Grep on direct
regular files under verified `[[repos]]` roots. The source extensions above
now also include `.html`, `.css`, `.scss`, `.json` and `.md`. Grep can also
search a directory. Glob uses a directory and a relative pattern. The
Guard checks the whole directory tree even when a pattern narrows the
results. It leaves the decision to Claude Code if any entry is unsafe or
unverified, a file type is outside this list, or the tree exceeds 4,096
entries. Searches can still target a smaller clean folder.

The earlier exclusions for hidden paths, links, special files, private
names and paths outside verified roots still apply. This includes hard
links to the settings file. The Guard also excludes `appsettings*.json`,
`local.settings.json` and `launchSettings.json` in any case. These name
checks cannot detect credentials stored under an ordinary file name.

Allowing every extension would expose unrelated settings and data.
Keeping all repository searches subject to prompts would interrupt
routine investigation even in a verified source folder.

## Bundled Guard in 0.2

Run the PreToolUse hook with Node.js 24 or newer. Ship the JavaScript
bundle, WebAssembly runtime, Bash grammar and license notices together.
This works before setup without running npm or loading local packages.
Clear Node startup overrides and block a failed hook invocation.

The Bash parser exposes nested commands and redirections for inspection
without executing the input. Check every denial before prompts, and
prompts before any narrow permission grant. Unresolved syntax cannot
earn a grant. The Guard is still a preflight check. Dokimos isolates its
own document helpers separately under ADR-0009.

Validate the bundled assets against a fresh build and run
the Guard tests without installed packages in the plugin directory.

## Playwright Drafts in 0.2.6

The verified launcher may create a new private draft with the default path.
Guard asks for every explicit destination or overwrite. Dokimos independently
refuses linked paths and requires an existing visible folder in a configured
repository for application tests. It publishes owner-only files.

## Amendment on trust receipts and non-allowlisted operational subcommands (0.2.47)

The Guard protects `workspaces.trust` alongside `*.allow` files with Tier 2
`ask` on file edits and shell commands. New operational subcommands that grant
trust, issue independent reads, mutate ledger state outside reports, or execute
workspace test code (`trust`, `readback`, `records`, `fact`, `run-tests`) are
excluded from Tier 3 auto-allow so every invocation stays user-confirmed.
Read-only Jira duplicate search (`ticket "<phrase>" --search`) uses only
`acli jira workitem search` and stays within the read-only Jira boundary.
