# Dokimos

Test a staging site from Claude Code. Dokimos connects tickets to affected pages, remembers browser controls and saves evidence locally.

## Install

Use native Linux or Ubuntu on WSL2 with Python 3.12+, uv, Git, Claude Code and Linux Chrome or Edge. WSL2 needs WSLg for sign-in and supports only the default, per-connection browser.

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

- `/dokimos:map` refreshes the source map. Add a phrase or route to [explain saved behavior](docs/knowledge.md) without refreshing.
- `/dokimos:explore /orders` checks a route.
- `/dokimos:test PROJ-123` verifies a ticket. Jira access is read-only.
- `/dokimos:audit` reviews tool use, cache reuse and avoidable work in your latest run.
- `/dokimos:debrief` prepares a redacted summary of Dokimos issues for you to review and copy.

You can also [check an exported PDF privately](skills/setup/pdf-check.md) in a separate terminal.

Browser actions can change staging data. Keep `.dokimos/` private, including reports and screenshots in `.dokimos/runs/`.

## Keep a shared browser open (native Linux only)

By default, closing a tool connection closes its browser. To keep one visible Chrome window per project between connections, set `shared = true` and `headless = false` under `[browser]` in `.dokimos/config.toml`. Run `/dokimos:setup` to check support and sign in personally to a separate profile. Close the sign-in tab, not the whole window. This requires a graphical desktop and a working Chrome sandbox. It is unavailable on WSL and systems where Dokimos cannot verify native Linux.

**Later sessions can see earlier drafts, history and workspace choices.** Use only a trusted project and account. One client controls the page at a time, even while idle. Disconnect that client before taking over. A temporary reset uses a different browser; an approved saved reset replaces the shared tabs and can discard unsaved work.

The browser stays open after an ordinary tool disconnect. Real Claude Code exit and `/clear` are unverified. A host that stops the entire session may also stop the browser. Save drafts and request `browser release` through `/dokimos:setup` before logout, shutdown or a plugin update.

Even an ordinary shutdown can permanently block sharing if cleanup is interrupted. Never remove a lock or force a process to stop. Set `shared = false` and reconnect to use the separate default profile. This does not close a remaining window or repair the shared profile. Confirm shutdown and remove the `shared` setting before downgrading.
