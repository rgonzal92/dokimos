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
