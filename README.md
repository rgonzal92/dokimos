# Dokimos

Test a staging web app from Claude Code. Dokimos drives a signed-in browser
and saves reports and screenshots locally. Configure source repositories
to link code and tests to pages. You can also start with a ticket or a
request and a known route without building a Source Map.

## Install

Requires native Linux or Ubuntu on WSL2 with Node.js 24 LTS,
npm, Git, Claude Code and Linux Chrome or Edge. WSL2 needs WSLg for sign-in and supports only
the default per-connection browser.

Open an application folder in a Git working tree. Both setup and `init`
require Git so they can verify that private files stay out of version control.
If you want to create a repository in an ordinary folder, run `git init`
yourself first. Source folders can still be outside Git.

In that folder, install Dokimos for your local project:

```sh
claude plugin marketplace add --scope local rgonzal92/dokimos
claude plugin install --scope local dokimos@dokimos
```

Start Claude Code there and run `/dokimos:setup`. Review and approve the locked npm packages
when prompted, enter your staging settings, review the proposed edit to
`.dokimos/config.toml` and sign in personally when asked. For Jira tickets,
sign in to `acli` first (see [Jira setup](skills/setup/SKILL.md)).

Review the real `--install` command and lock fingerprint before approving.
An optional `target_scope` remembers the expected visible tenant or organization without
granting permission to switch or make changes. Replace `target_agency` with
`target_scope` and move `start_check.agency` to `start_check.context_markers.scope`.
For multiple markers, supply every configured selector and value in `live.context`.

For an existing Workspace, run setup again. Dokimos checks the earlier
records, imports them once into `.dokimos/ledger.db` and preserves the
original files. Keep those files if setup stops. After correcting the
reported problem, run setup again. Finish any open earlier runs before
starting new browser work. If you configured sources, refresh the Source
Map in `.dokimos/map.db` with `/dokimos:map`. The first write upgrades the map to format 4 and
backs up the original in `.dokimos/` as `map-v1.db`, `map-v2.db` or `map-v3.db`
according to its original format.
To go back, close all clients and restore the matching backup as `map.db`
without the newer WAL and SHM files. Later map changes will be lost.

Optional Jira and GitLab access uses the sign-in saved by `acli` and
`glab`. These commands need Bubblewrap. Non-interactive PDF checks also need
Poppler utilities, libseccomp and `prlimit`. Extracted text cannot verify
visual layout.

## Commands

Type these in Claude Code:

| Command | Purpose |
| --- | --- |
| `/dokimos:setup` | Configure the project, sync configured sources and verify browser sign-in. |
| `/dokimos:login [fresh]` | Check the saved staging sign-in and sign in again if it expired. Add `fresh` to switch accounts. |
| `/dokimos:map` | Refresh the local Source Map (never opens the browser). |
| `/dokimos:explain <phrase>` | Explain a saved feature, route, symbol or setting offline. |
| `/dokimos:impact <file, symbol or route>` | List the pages, controls, APIs, rules and tests a change can affect. |
| `/dokimos:generate-smoke <target>` | Save a core smoke Test Plan (P0–P1) under `.dokimos/plans/`. |
| `/dokimos:generate-regression <target>` | Save a full regression Test Plan (P0–P3) under `.dokimos/plans/`. |
| `/dokimos:run <plan> [IDs]` | Run a saved Test Plan (or selected case IDs) on staging. |
| `/dokimos:test <ticket>` | Plan and run regression checks for a Jira ticket in one step. Add `--goal "CHECK BEHAVIOR"`, `"REPRODUCE"` or `"VERIFY FIX"` to override the default. |
| `/dokimos:bug-hunt <target>` | Hunt for defects on affected staging pages. |
| `/dokimos:findings [query]` | List or search saved defects, filter with `--route <path>`, or inspect an ID. |
| `/dokimos:debrief` | Trace session blockers through Dokimos source and draft a redacted report (verify locally with `debrief-check` before sharing). |

`<target>` accepts a ticket key, `--diff <base>`, route or symbol (and a
feature phrase for planners).

Start with an objective, a ticket or both. Page hints are optional. The agent can investigate without a saved map.

```text
/dokimos:test --request "Verify that a viewer cannot change a pending request"
/dokimos:test QA-123 --request "Include the viewer role"
```

The [planning guide](skills/run/planning.md) explains how to save and
edit a case list. Automatic planning defaults to CHECK BEHAVIOR. The
`run-tests` launcher supports Node and API test files only. Review and
run exported browser specs separately in an authorized environment.

## Application Memory

Dokimos can remember where a setting appeared during a recorded browser
check. It keeps the observation in the local ledger and omits the value.
A later planning request can use the same page even without a Source Map.
Treat these hints as untrusted leads. Current requirements and fresh evidence
still determine the verdict.

Use a separate workspace per application. Set the application revision,
account, role and every applicable organization or tenant marker in setup.
The marker selectors and labels must match the recorded check. Moving the
workspace, changing the sources configured for it, changing identity or
switching revisions can hide earlier hints. Browser observations age out
of recall after 30 days. Scoped maps can reuse browser controls for a single
verified identity and revision. Other contexts use fresh references or
source locators. Keep separate workspaces when switching between tenants.

Frame hints require a clean check in the same chain of approved frames.
Each owner needs a unique test ID, ID or name made of letters, underscores
or hyphens. Changing documents during a check, ambiguous owners and URLs
with queries or fragments prevent learning. Route-only lookups omit frame
hints. Use `fact list --batch BATCH` with a recent check in the frame.

To allow the agent to save short technical observations, set
`learn_observations = true` above the first TOML section and review the
changed settings through setup. This option defaults to off. It does not
authorize any application action. Turning it off stops new agent notes.
Existing local records remain. Keep private data and copied page text out
of summaries. See the [planning guide](skills/run/planning.md) for the
receipt and correction commands. A recovery hint requires a recent failure
linked to the same open finding and expires after seven days.

For an upgrade, close clients and run setup. Ledger format 7 retains earlier
records and saves a private SQLite backup such as `ledger.db.v6.backup`.
Keep a matching copy of the rest of the workspace, including evidence images.
Use `fact list --history` only for manual review of unverified workspace notes.
Earlier unbound facts cannot become automatic guidance.
A newly reviewed revision with the same verified identity can replace the
browser cache. Other identities cannot take it over. Context limits scoped
finding history to matching evidence. Review the ledger directly for history.

### Compatibility and verification

Use `plans --help`, `report --help` or `fact --help` for examples.
The redundant `run-tests --runner node`, `records --cleanup` and manual
`fact save --route` forms are deprecated. Omit the runner, use recorded
browser deletion receipts for cleanup and use `fact save --batch` to learn.
Manual notes remain available through `fact list --history`.

A verified fix needs the original expectation and authority. If only wording
or citation changed, the user can compare both batches and personally add
the printed digest to `~/.local/share/dokimos/requirements.allow` (owner
only, mode 0600). Each digest covers one workspace, finding and pair of
evidence records. It grants no action permission. Keep genuine requirement
changes open for separate disposition. Never let the agent edit this file.

## Check page stability

For a stability check, add
`"stability":true` to the individual report batch. The Run Report shows
unexpected layout shifts and main-thread freezes during that action. Use
these measurements to investigate responsiveness. Functional verdicts use
the recorded evidence for the expected behavior.

## Export a Playwright draft

Use `dokimos export spec RUN --case CASE` through the launcher, or supply a
Finding ID in place of RUN. For a single case you can omit `--case`. New runs
can supply the verified controls and UI Checks. Older or incomplete attempts
cannot be reconstructed. The preview and private `.dokimos/exports/` file
contain placeholders for form values. Review the skipped test and its setup
before enabling it in an authorized test environment.

## Safety and privacy

- **Browser authorization** requires personal review of the exact workspace
  and configuration. Set `policy.environment` to `isolated` for disposable
  systems, `read_only` for a server-enforced read-only account with visible
  account and role markers, or `live` for specifically approved effects.
  In `live`, reviewed `allow_writes` grants cover listed routine effects with
  verified account, role, scope and state. Shared changes, dialog answers,
  sends and non-owned deletion require separate approval.
  Run `trust` after reviewing changes. Use `scope` as the exact marker key
  for `policy.scope`. Only isolated workspaces support mutating test runs.
- **Keep local files private**: `.dokimos/` stores plans, reports and full-page
  screenshots (including visible form values). Use fictional data and review
  screenshots before sharing.
- **Dedicated browser profiles**: Sign-in profiles under
  `~/.local/share/dokimos/profiles/` can retain cookies and browsing history
  without OS keyring protection.

## Updates

Update Dokimos from Claude Code; if an update stays pending, save open work and
run `/reload-plugins` or start a new session. Release a
[shared browser](skills/login/SKILL.md) before updating. Run `/dokimos:setup`
if packages changed, and run `/dokimos:map` if an older Source Map needs a
refresh.

To compare an installed plugin with a local wrapper or checkout, run `doctor`
from the same application folder and compare the printed version and build hash
(matching hashes mean the checked files match).

## Guides

- [Knowledge lookups and map warnings](docs/knowledge.md)
- [Shared browser and recovery](skills/login/SKILL.md)
- [Record preparation and shared settings](skills/run/SKILL.md) and
  [intermittent symptoms](skills/run/recording.md)
- [Private PDF checks](skills/setup/SKILL.md#check-one-exported-pdf)
- [Glossary](GLOSSARY.md) and [ADRs](docs/adr/)
