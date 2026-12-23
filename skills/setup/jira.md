# Personal Jira choices

In the setup question offer four choices for a specific HTTPS site and
project key. Default to neither. The user can trust the dedicated field
only, the explicitly headed Acceptance Criteria section only, or both.
Explain that each choice applies to current criteria on that project
across Workspaces. In the same question offer **attachment metadata**
separately, off by default. This permits checking a named attachment on
that project. It grants no criteria trust or download access. A chat
answer alone changes no permission.

Use the user's project key and exact dedicated field ID, if supplied, in
`[jira]` as `project_key` and `acceptance_criteria_field`. These settings
select what to read. They cannot grant trust. Verify the field ID with
the user. Never substitute a summary, comment or ordinary description.

## User steps

Only the user creates or edits `~/.local/share/dokimos/jira.allow`.
Never edit it for them. Keep the directory private (0700) and the file
owner-only (0600), outside the Workspace and free of links. After doctor
passes, the user can create a missing file with
`sh -c 'umask 077 && set -C && : > "$HOME/.local/share/dokimos/jira.allow"'`.

Show the exact site, project and source for review. Use the lowercase HTTPS
origin from the live Jira `self` URL, without a trailing slash. It can differ
from a custom domain in the browser. Check the signed-in site with
`doctor --jira`. Read a live `ticket <KEY>` with acceptance criteria and find
the origin in the criteria citation or grant note. If they differ, use the
ticket's origin. The user can calculate the SHA-256
of each chosen line locally. Use the uppercase project key and exact field ID
or literal `section`. For the separate attachment choice use `attachments`.
Use one space between words.

```sh
printf %s 'jira https://jira.example.test PROJ customfield_10000' | sha256sum
printf %s 'jira https://jira.example.test PROJ section' | sha256sum
printf %s 'jira https://jira.example.test PROJ attachments' | sha256sum
```

Or create or append only the chosen lines in one user-run command (owner-only
mode 0600, refusing symlinks; keep only the approved lines):

```sh
sh -c 'umask 077 && f="$HOME/.local/share/dokimos/jira.allow" && [ ! -L "$f" ] && {
  printf %s "jira https://jira.example.test PROJ customfield_10000" | sha256sum
  printf %s "jira https://jira.example.test PROJ section" | sha256sum
  printf %s "jira https://jira.example.test PROJ attachments" | sha256sum
} | awk "{print \$1}" >> "$f"'
```

The user adds just the 64 lowercase hex digits for each choice, one per
line. To revoke, remove that line. To trust neither criteria source, remove the
field and section lines for that site and project. To disable attachment
metadata, remove its line separately. Leave other approvals alone.

A live read must verify the site and issue. A missing or invalid file,
an unverifiable response or a copy supplies leads only. A Trusted Jira
Criterion can establish an expectation. It never supplies Case Intent,
permits a Live Effect or changes read-only Jira access.

For attachment evidence use the configured project key and approved site
per Evidence in `${CLAUDE_PLUGIN_ROOT}/skills/test/verification.md`.
The built-in Jira reader and Guard support ticket views and attachment
lists only for this check. On installation changes, recheck local tool
help and the Guard before use. If uncertain, skip the lookup. Never add
credentials, sign in again for attachments or make Guard exceptions.
