# Dokimos

Test a staging site from Claude Code. Dokimos connects tickets to affected pages, remembers browser controls and saves evidence locally.

## Install

Use Arch Linux or Ubuntu on WSL2 with Python 3.12+, uv, Git, Claude Code and Chrome or Edge. On WSL2, use a Linux browser with WSLg and keep the checkout under `~/Projects`.

1. Clone this repository. Run `./scripts/setup.sh` inside it. Keep the checkout and put `~/.local/bin` on your PATH.
2. In your application folder, run `dokimos init`.
3. Edit `.dokimos/config.toml`. Set the staging URL, source folders and sign-in hosts. For Jira, configure the project key and sign in to `acli`.
4. Run `dokimos doctor`, then `dokimos auth login`. Close the browser once the application loads.
5. In Claude Code, replace `OWNER` with the GitHub repository owner and run both commands.

```text
/plugin marketplace add OWNER/dokimos
/plugin install dokimos@dokimos
```

## Use

- `/dokimos:map` refreshes the source map.
- `/dokimos:explore /orders` checks a route.
- `/dokimos:test PROJ-123` verifies a ticket. Jira access is read-only.

Browser actions can change staging data. Keep `.dokimos/` private, including reports and screenshots in `.dokimos/runs/`.
