# Personal Jira criteria

In the setup question offer four choices for a specific HTTPS site and
project key. Default to neither. The user can trust the dedicated field
only, the explicitly headed Acceptance Criteria section only, or both.
Explain that each choice applies to current criteria on that project
across Workspaces. A chat answer alone changes no permission.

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

Show the exact site, project and source for review. The user can calculate
the SHA-256 of each chosen line locally. Replace the example with the
verified lowercase site without a trailing slash, uppercase project key
and exact field ID or literal `section`. Use one space between words.

```sh
printf %s 'jira https://jira.example.test PROJ customfield_10000' | sha256sum
printf %s 'jira https://jira.example.test PROJ section' | sha256sum
```

The user adds just the 64 lowercase hex digits for each choice, one per
line. To revoke, remove that line. To return to neither, remove both for
that site and project. Leave other approvals alone.

A live read must verify the site and issue. A missing or invalid file,
an unverifiable response or a copy supplies leads only. A Trusted Jira
Criterion can establish an expectation. It never supplies Case Intent,
permits a Live Effect or changes read-only Jira access.
