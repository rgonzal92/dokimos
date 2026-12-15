# Dokimos

Test a staging site from Claude Code. Dokimos connects tickets to affected pages, remembers browser controls and saves evidence locally.

## Install

Use Arch Linux or Ubuntu on WSL2 with Python 3.12+, uv, Git, Claude Code and Linux Chrome or Edge. WSL2 needs WSLg for sign-in.

Run these commands in your application folder to enable Dokimos just for you in this project.

```sh
claude plugin marketplace add --scope local rgonzal92/dokimos
claude plugin install --scope local dokimos@dokimos
```

Start Claude Code there and run `/dokimos:setup`. Approve the Python packages, confirm your staging settings and sign in through the browser. If the browser tools are disconnected, select Reconnect for Dokimos in `/mcp`.

The sign-in profile in `~/.local/share/dokimos/profiles/` can retain cookies and browsing history. Keep it private.

Run setup again if an update requests new packages. For Jira, sign in to `acli`.

## Use

Type these commands yourself in Claude Code and check the Dokimos tools in `/mcp` when prompted.

- `/dokimos:map` refreshes the source map.
- `/dokimos:explore /orders` checks a route.
- `/dokimos:test PROJ-123` verifies a ticket. Jira access is read-only.
- `/dokimos:audit` reviews tool use, cache reuse and avoidable work in your latest run.
- `/dokimos:debrief` prepares a redacted summary of Dokimos issues for you to review and copy.

You can also [check an exported PDF privately](skills/setup/pdf-check.md) in a separate terminal.

Browser actions can change staging data. Keep `.dokimos/` private, including reports and screenshots in `.dokimos/runs/`.

### Starting fresh after `/clear`

Run `/dokimos:test` or `/dokimos:explore` as usual. A new conversation alone is no reason to run setup or `auth status --live`. A separate check can return `BUSY` while the browser is using your saved profile.

- After `/clear` or a conversation switch, the previous page may still be open. The instructions tell Claude to ask before closing all Dokimos tabs on this connection. **Save unfinished work first.** If you decline, Claude should stop without inspecting the old page.
- With your permission, Claude should reset once to a blank page using your saved profile, then check the visible account and workspace on the approved site. A valid sign-in can carry over. A site may ask you to sign in again or restore a saved draft.
- After a clean exit and restart, an unused connection starts blank. Within the same conversation, including after `/compact`, keep the current page. Neither case needs an extra reset.

These are instructions for Claude. Dokimos does not detect conversation changes automatically. If in doubt, tell Claude you changed conversations before using the browser.

Initial setup, personal sign-in and recovery from an expired login or temporary browser still require a live check with permission while the profile is free. If you see `BUSY` or `LOCK_PRESENT`, stop. Close only a browser you recognize and are ready to close. Never delete a lock or force a shutdown. Follow `/dokimos:setup` for recovery.
