# 19. Read staging versions from GitLab at run start

Status: Accepted

Staging Pages may expose no version, and different components can deploy
independently. The Workspace can name GitLab component targets by ID, host,
project path, and either environment or release tag prefix. The user
maintains glab sign-in outside the Workspace. Settings hold target names
and a total lookup timeout. Doctor checks for the executable without a
network request. The runner uses saved glab sign-in for the named host and
omits environment tokens and CI auto-login.

At Run Report start and on a recorded deployment change, Dokimos runs
fixed GET requests with glab outside the Workspace. It reads the latest
successful deployment for the chosen environment, using its deployed tag
or commit, or the latest published release matching the prefix. Release
search checks at most the 100 newest entries. A deployment's associated
merge requests and a release's shipped text can supply exact ticket keys
and commit IDs. An incomplete link lookup or evidence of reverted or
unfinished work leaves its links unverified. Only validated identifiers
and fixed diagnostic text enter the Run Report. The client discards raw
responses and bounds output and elapsed time.

The report stamps these versions as `history` and carries them into local
Findings. Cases declare component dependencies and, for VERIFY FIX, the
parts carrying the correction. Every named fix component needs an exact
GitLab link or explicit user confirmation tied to the running revision.
The Guard applies [ADR-0008](0008-guard-hook-enforces-read-only-jira.md)
to direct glab commands.

When an opening version lookup fails, ordinary checks can grade on
evidence at an unrecorded revision, with a visible Deployment Gap.
User-confirmed versions can replace missing component versions. VERIFY FIX,
General QA build pinning, and Live Effect approval retain their own
requirements. See [ADR-0016](0016-derive-reports-from-case-evidence.md).

We kept the local glab sign-in so the runner needs no Workspace credential
store. Source Map, Git history and successful pipeline status alone cannot
establish that an application revision reached the target environment.

## 2026-12-23 amendment — Workspace-maintained revisions

Workspaces that maintain the application revision in `.dokimos/config.toml`
may opt in to `[app].revision`. Dokimos records it at run start and marks
matching single-revision batches `revision_source="config"`. An applicable
component rollout, including evidence from configured GitLab targets for
declared case dependencies, takes precedence. The Workspace value supplies
the single-revision path when no component rollout applies. If the case has
dependencies, every one must be explicitly recorded as unrecorded by the
opening GitLab lookup to use this path. The existing unrecorded fallback
without a configured revision is unchanged. See [ADR-0016](0016-derive-reports-from-case-evidence.md)
for VERIFY FIX and rechecks.

## 2026-12-24 amendment — Workspaces without a version source

Without GitLab targets, an `[app].revision` or a visible build, ordinary
checks blocked even though the same browser evidence could establish
behavior after a failed GitLab lookup. Asking for a revision on each run
did little to help users who had no way to see it.

When no version source is configured and no deployment evidence applies,
a `Current` CHECK BEHAVIOR or REPRODUCE check may grade PASS or FAIL with
revision and source `unknown`. Dokimos marks these batches when issued so
older journals keep their original verdicts. The Run Report shows
**Application revision unrecorded** and a nonblocking Deployment Gap.

A fix claim must identify the deployed build. Keep the revision and
correction requirements for VERIFY FIX, superseding a FAIL and verifying
a Finding. A failure without a known revision cannot serve as the baseline
for verification. General QA build pinning and action approvals still apply.

## Client isolation in 0.2.3

Use the user's existing `glab` sign-in for read-only deployment queries.
The sandbox exposes the necessary sign-in configuration read-only and
hides private run files and approval lists. Missing or conflicting
revision evidence leaves the affected component unverified.
