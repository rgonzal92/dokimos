# Dokimos

Test a staging site from Claude Code. Dokimos connects tickets to affected
pages, remembers browser controls and saves evidence locally.

## Install

Use native Linux or Ubuntu on WSL2 with Python 3.12+, uv, Git, Claude Code and
Linux Chrome or Edge. WSL2 needs WSLg for sign-in and supports only the default,
per-connection browser.

Run these commands in your application folder to enable Dokimos just for you in
this project.

```sh
claude plugin marketplace add --scope local rgonzal92/dokimos
claude plugin install --scope local dokimos@dokimos
```

Start Claude Code there and run `/dokimos:setup`. If prompted, approve the
Python packages. In the same conversation, enter your staging settings in one
reply and review the proposed edit to `.dokimos/config.toml`. Setup checks those
settings before browser sign-in. The tools connect before installation and
start using the approved packages on the next tool call. You can stay in the
same conversation.

Before your first sign-in, setup asks once to create a private profile, let you
sign in personally and load the verified session. The profile in
`~/.local/share/dokimos/profiles/` can retain cookies and browsing history
without OS keyring protection. In default mode with no open page, repeat setup
checks saved sign-in without asking. It asks before a new login or closing an
open page.

For Jira, sign in to `acli`. If the Context Packet says `Ticket clipped`, use
`dokimos ticket PROJ-123` and follow the `--page` hints. Add `--paste @file` on
every page to read a local copy offline. By default the command reads that
ticket and its available comments. For a specific question, Dokimos can
follow selected Jira links up to two steps on the same verified site.
Comments and copies can help you investigate. They cannot set a passing result.

In [Jira setup](skills/setup/jira.md), you can trust a project's dedicated
field, its headed Acceptance Criteria section, both or neither. Neither is
trusted by default. Dokimos checks the source again before grading. A separate
opt-in lets it check attachment metadata. It never downloads attachments.
If an image or recording matters, it asks for the smallest useful still,
excerpt or timestamped description when it collects open questions.

## Updates

Update Dokimos in Claude Code and keep working. If Claude Code still shows a
pending update, save open work and use `/reload-plugins` or start a new session.
For a shared browser,
[release it first](#keep-a-shared-browser-open-native-linux-only).

Dokimos keeps your settings, reports, approvals and Intent Locators. It checks
compatible packages on first use and reuses them in place. Keep Git, Python and
uv available to Claude Code. We tested with uv 0.13.15. Older projects may still
need their own packages, so Dokimos leaves them alone.

Use a direct plugin data path without symbolic links. Keep the data folder, its
parents, Python and package files protected from other writers. If setup flags
shared write access, check the named location before removing group and other
write access with `chmod go-w`. Never change a shared folder without its owner's
agreement.

- If packages changed or the installation cannot be verified, run
  `/dokimos:setup`. Installing a separate copy requires your approval. Declining
  leaves the old copy intact.
- If your saved map comes from 0.1.9 through 0.1.18, run `/dokimos:map` once. A
  normal sync refreshes the saved definitions and links.
- If your saved map comes from 0.1.38 or earlier, run `/dokimos:map` once.
  Routes that name their ID part, such as `/orders/:orderId`, then share one
  page with visited records, shown as `/orders/:id`.
- `/dokimos:explore` is now `/dokimos:bug-hunt`. Old reports in `.dokimos/runs/`
  stay readable.
- Runs now ask once, at the end, about anything that needs you. To let runs
  save, create or edit records in one staging agency without asking, run
  `/dokimos:setup`. Confirm the exact Standing Approval in the Guard's edit
  prompt along with your other settings.
- `/dokimos:map <phrase>` still works for this release. Use
  `/dokimos:explain <phrase>` instead.
- If browser tools still show an older release, save drafts before reconnecting
  through `/mcp`. Checking the version alone never needs a browser reset or
  sign-in.

When comparing an external wrapper with the plugin, run both from the same
application folder. Compare the version and build hash in doctor. Matching
hashes mean the checked files match. Different installations can share that
hash. Check the wrapper locally for the launcher it calls and the data and
project folders it passes. A wrapper using the current directory changes
workspaces when you change folders. Keep local paths private. Old cached copies
need no cleanup.

## Use

Type these commands yourself in Claude Code and check the Dokimos tools in
`/mcp` when prompted.

Understand the code. These read the saved map and never open the browser.

- `/dokimos:map` refreshes the Source Map.
- `/dokimos:explain side panel` [explains saved behavior](docs/knowledge.md)
  without refreshing the map.
- `/dokimos:impact src/Panel.tsx` lists the pages and rules a change can affect.
  The preview shows up to ten pages. To investigate an omitted page, reuse
  the printed `--after` value with the same target and limit. If the saved map
  changed, restart just that lookup.

Plan checks. These save a private Test Plan in `.dokimos/plans/` that you can
read. Ask Dokimos for changes, so its counts and links stay right. Text you
edit yourself in the `.md` is kept as a separate copy. If a save stops partway
through, the Markdown file may be missing. Run `dokimos plans` to restore the
copy that matches the saved plan. Your edits stay in `<plan>-edited-*.md`
when Dokimos publishes a new copy.

Where a ticket lacks a rule, the plan suggests an expected result
marked `UNCONFIRMED`. After saving, the command asks you once to confirm or
correct every suggestion. For ticket tests without formal criteria,
Dokimos can grade a clear ticket statement supported by verified source.
Look for **Ticket + Code** and both citations in the plan and report.
Set `strict_confirmation = true` under `[jira]` in `.dokimos/config.toml`
before a run to require manual confirmation instead. Code alone stays a lead.
Neither source grants permission to make changes.

- `/dokimos:generate-smoke PROJ-123` plans the core browser checks (P0–P1).
- `/dokimos:generate-regression PROJ-123` ranks checks from P0 to P3. It keeps
  every distinct risk. Each run takes about 20 of them.

Both accept a ticket, route, symbol, feature phrase or `--diff <base>` (for
example, `--diff main`). The Context Packet lists Existing Tests by Page so both
plans can focus on gaps. Dokimos checks what the test actually asserts before
claiming coverage. Dynamic routes or helpers may leave tests unlisted.
Plans connect each ticket claim
and affected page to a check, a reason for exclusion with evidence, or a Gap.
A shared component alone makes a page a lead. Running selected cases still
grades only that selection.

For a save, you can ask Dokimos to check the HTTP status of the request
the browser already sends. A successful response alone cannot show that
the right value was saved. You can also ask for a local accessibility scan
of a specific screen or dialog. It checks button names, form labels, image
alternatives and text contrast. Keyboard and screen reader testing still
need human review. Both checks are off by default. Confirm required checks
for the run and approve changes to staging separately.

Dokimos leaves response values, GraphQL operation outcomes and independent
reads after saving unverified. Checks that require a unit test, a separate
API test or manual work appear under Outside browser.

Run checks on staging. These use the browser and save evidence.

- `/dokimos:run .dokimos/plans/<plan>.md C1 C3` runs those cases of a
  saved plan. Without case IDs it runs the next batch by risk. Ask it to continue
  with the next batch later.
- `/dokimos:test PROJ-123` plans regression cases and runs them in one step.
  Jira access is read-only. Dokimos checks expected behavior by default,
  tries to reproduce open bugs and verifies fixes when a version source is
  available. The plan and report explain the choice. Override it with
  `/dokimos:test PROJ-123 --goal "REPRODUCE"`, `"VERIFY FIX"` or
  `"CHECK BEHAVIOR"`.
- `/dokimos:bug-hunt /orders` hunts for defects on a route. It starts with up to
  10 affected pages and can expand to 15 when new risks justify it.

Your stated goal takes priority. Otherwise Dokimos uses the evidence for
each check to choose between checking a rule, reproducing a symptom and
verifying a deployed fix. If the goal is unclear, it asks about that case
after independent checks. A ticket marked Done cannot prove deployment.
Selecting saved cases keeps exactly those cases in scope.

A UI Check can verify a live control and save screenshot and error evidence in
one browser call. A failed check stops the remaining steps. Text checks exclude
form values.

**Screenshots save everything visible in the browser**, including form
values, on both success and failure. Dokimos saves the original image.
Use fictional data and review images before sharing them.

Both `/dokimos:test` and `/dokimos:run` save any suggestions you confirm or
correct in the original plan. Only those rows change. Later runs reuse your
answers. You still control which actions can change staging.

A run finishes every case it can, then asks you once about the rest. Without
your answer, those cases stay BLOCKED. A
[Standing Approval](docs/adr/0005-standing-approval-for-routine-changes.md) lets
runs save, create and edit in your named agency without asking. Deletes,
messages and commands to equipment always wait for you. One answer covers every
step toward the target and effect you approved, until that run ends. Claude Code
asks you before anything edits `.dokimos/config.toml`.

Reports keep unrelated mapping warnings, tentative leads and unknown automated
test coverage visible as advisories. Missing evidence for a requested check
still blocks a pass. A shared control alone does not add a page to your ticket.

Dokimos looks for an eligible existing record first. If preparation is
needed, designate a test record and check each proposed effect. Personal
grants are specific to the change and run. Shared staging display switches
also need an application that can reject concurrent edits and confirm who
made the change. Restoration needs its own approval. If confirmation is
missing, the report lists the work left for you. See
[record preparation and shared settings](skills/run/preparation.md).

When a deployment changes, confirm which components are running. Dokimos
keeps results only for checks with unchanged dependencies and conditions.
For [intermittent symptoms](skills/run/intermittent.md), it can collect
independent read-only samples in one browser call when the app shows a
sequence number and revision. A timeout leaves the check unresolved.

Review results.

- `/dokimos:findings` lists saved defects. Add words to search or an ID for
  its history. Use `/dokimos:findings --route /orders` for open and reopened
  Findings on one page. Add `--page 2` to continue when prompted.
  Confirmed observations can share an ID across pages. A matching title
  alone leaves them separate. Verification needs fresh evidence for every
  affected behavior on the corrected deployment. One confirmed recurrence
  reopens the defect. Reading the report never changes its status.
- `/dokimos:audit` checks tool use, Source Map evidence and reuse across runs.
- `/dokimos:debrief` traces bugs and blockers from this session through shipped
  Dokimos source and design records. Both use the redacted
  `dokimos audit --detail` snapshot and prepare synthetic examples for a builder.
  Run `debrief-check` on the draft first. It names each line that may hold an
  address, path, identifier or secret. It accepts most of Dokimos's own names,
  its source file paths and whole lines copied exactly from its source. It
  flags a few names that could be websites, such as `batch.build`. It cannot
  find every private detail.

You can also [check an exported PDF privately](skills/setup/pdf-check.md) in a
separate terminal.

Browser actions can change staging data. Keep `.dokimos/` private, including
plans in `.dokimos/plans/` and reports and screenshots in `.dokimos/runs/`.

## Start after `/clear`

When you run `/dokimos:test` or `/dokimos:bug-hunt` in a new conversation, the
previous browser page may still be open. In default mode Dokimos asks before
closing a page that is still open, so save your work first. In default mode,
resetting a healthy Saved Profile opens one clean tab in the same browser. This
clears drafts and keeps session-only sign-in until you disconnect. Expiry, a
crash, a reset after a popup stop or a switch to temporary mode closes the
browser and can end your sign-in. Declining stops the task before it reads or
changes the old page. When no page is open, the run starts without asking, and
each run closes its own page when it finishes. The next run can reuse the
untouched saved tab on this connection. Site data, history and Agency choices
can persist.

Continuing the same task after `/compact` keeps the current page if the
connection is unchanged. Shared mode keeps the draft and checks the visible
account and Agency again. You don't need to rerun setup just because you cleared
the chat.

After changing browser settings, save open drafts before reconnecting through
`/mcp`. In default mode with no page or a blank tab, setup can load the new
settings without reconnecting.

## Keep a shared browser open (native Linux only)

By default, closing a tool connection closes its browser. To keep one visible
Chrome window per project between connections, set `shared = true` and
`headless = false` under `[browser]` in `.dokimos/config.toml`. Run
`/dokimos:setup` to check support and sign in personally to a separate profile.
Close the sign-in tab, not the whole window. This requires a graphical desktop
and a working Chrome sandbox. It is unavailable on WSL and systems where Dokimos
cannot verify native Linux.

**Later sessions can see earlier drafts, history and Agency choices.** Use only
a trusted project and account. One client controls the page at a time, even
while idle. Disconnect that client before taking over. A temporary reset uses a
different browser; an approved saved reset replaces the shared tabs and can
discard unsaved work.

The browser stays open after an ordinary tool disconnect.
Real Claude Code exit and `/clear` are unverified. A host that stops the entire
session may also stop the browser. Save drafts and request `browser release`
through `/dokimos:setup` before logout, shutdown or a plugin update.

Even an ordinary shutdown can permanently block sharing if cleanup is
interrupted. Never remove a lock or force a process to stop. Set
`shared = false` and reconnect to use the separate default profile. This does
not close a remaining window or repair the shared profile. Confirm shutdown and
remove the `shared` setting before downgrading.
