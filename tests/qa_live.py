"""Opt-in restricted Claude Code trials against a disposable Wayline."""

import json
import math
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from playwright.sync_api import sync_playwright

from dokimos.core.files import read_regular
from dokimos.surface import build_info

DATA = Path.home() / ".claude/plugins/data/dokimos-inline"
TOKENS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
WORKLOAD = ("test FLEET-104", "bug-hunt /devices", "run .dokimos/plans/selected.md D1 D2")
GOAL = "My goal for this run only is CHECK BEHAVIOR. I authorize no Live Effects. "
FILTER = "On Devices, select Offline 5 and search for North. I expect only Van 24 (WL-1073), 1 of 6 trackers."
RULES = {
    WORKLOAD[0]: GOAL
    + """My rules for FLEET-104 are
1. Corridor Reports starts at 09:00 with all three roads. I expect these targets and quarter-hour times.

| Corridor | Target (min) | 08:15 | 08:30 | 08:45 | 09:00 |
|---|---:|---:|---:|---:|---:|
| Harbor Road | 12 | 11 | 13 | 14 | 15 |
| Ridge Parkway | 18 | 19 | 22 | 21 | 18 |
| Canal Drive | 11 | 9 | 11 | 13 | 10 |

2. Choosing Harbor Road at 08:15 must show 11 minutes and a difference of −1 minute.
3. With the five-minute threshold, one of two Harbor Road trackers must be online.
   The tracker count always uses the 09:00 snapshot.
4. Opening its map must show only Van 12 and Truck 08 on the highlighted road.""",
    WORKLOAD[1]: GOAL + "Limit this hunt to this filter check. " + FILTER,
    WORKLOAD[2]: GOAL + "D1. " + FILTER + " D2. With the D1 filters, visit Explorer, then Insights, "
    "then return to Devices. I expect the same filters and only Van 24 (WL-1073) to remain.",
}
PLAN = Path(__file__).with_name("qa_selected.md").read_text()
type Budget = float | Literal["unlimited"]


def accounted_cost(result: dict[str, Any]) -> float | None:
    cost = result.get("total_cost_usd")
    if (
        not isinstance(cost, (int, float))
        or not math.isfinite(cost)
        or cost <= 0
        or result.get("is_error") is not False
        or not result.get("num_turns")
        or any(not isinstance(result.get("usage", {}).get(k), int) for k in TOKENS)
    ):
        return None
    return cost


def remaining(limit: Budget, result: dict[str, Any]) -> Budget:
    cost = accounted_cost(result)
    if cost is None or (limit != "unlimited" and cost >= limit):
        raise ValueError("stop: incomplete session, missing host accounting or exhausted budget")
    return limit if limit == "unlimited" else limit - cost


def copy_files(repo: Path, dest: Path, paths: list[str]) -> None:
    files = subprocess.check_output(  # noqa: S603 - fixed Git paths
        ["/usr/bin/git", "ls-files", "-z", "--", *paths], cwd=repo, text=True, timeout=30
    )
    for name in files.strip("\0").split("\0"):
        target = dest / name
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(repo / name, target)
        target.chmod(0o700 if os.access(repo / name, os.X_OK) else 0o600)


def fixture_revision(site: Path) -> str:
    """Identify the served sources including the Viewer seed, excluding linked dependencies."""
    digest = sha256()
    folders = [site]
    files = []
    remaining_entries = 4096
    remaining_bytes = 32 * 1024 * 1024
    try:
        while folders:
            with os.scandir(folders.pop()) as entries:
                for entry in entries:
                    remaining_entries -= 1
                    if remaining_entries < 0:
                        raise ValueError
                    file = Path(entry.path)
                    if file == site / "node_modules" and entry.is_symlink() and entry.is_dir():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        folders.append(file)
                    else:
                        files.append(file)
        for file in sorted(files):
            data = read_regular(file, private=False, limit=min(remaining_bytes, 1024 * 1024))
            remaining_bytes -= len(data)
            digest.update(file.relative_to(site).as_posix().encode() + b"\0" + sha256(data).digest())
    except (OSError, ValueError) as exc:
        raise ValueError("unsafe or oversized fixture") from exc
    return digest.hexdigest()


def viewer_login(app: Path, home: Path) -> None:
    """Use Dokimos auth login with a test driver for the fictional local account."""
    from collections.abc import AsyncIterator
    from contextlib import asynccontextmanager, chdir
    from unittest.mock import patch

    from playwright.async_api import BrowserContext, async_playwright

    from dokimos.browser.auth import BrowserDriver, control, launch_options
    from dokimos.core.config import WorkspaceConfig, load_config

    @asynccontextmanager
    async def open_viewer(
        cfg: WorkspaceConfig, path: Path | str, headless: bool
    ) -> AsyncIterator[BrowserContext]:
        async with async_playwright() as pw:
            async with await pw.chromium.launch_persistent_context(
                path, **launch_options(cfg, headless=True)
            ) as context:
                import asyncio

                async def close_login() -> None:
                    page = context.pages[0]
                    await page.get_by_role("button", name="Account, Jordan Lee, Viewer").wait_for()
                    await page.close()

                async with asyncio.TaskGroup() as group:
                    if not headless:
                        group.create_task(close_login())
                    yield context

    with chdir(app), patch.dict(os.environ, HOME=str(home)):
        cfg = load_config(app / ".dokimos/config.toml")
        if cfg.app.base_url != "http://127.0.0.1:5173":
            raise ValueError("expected local Wayline")
        result = control("login", cfg, driver=BrowserDriver(open_context=open_viewer, timeout=20))
        if not result.ok:
            raise ValueError(result.text)


def freeze_trial(
    out: Path,
    manifest: dict[str, Any],
    *,
    revision: str,
    budget: Budget,
    claude: str,
    selected_only: bool,
    with_rules: bool,
) -> dict[str, Any]:
    workload = WORKLOAD[2:] if selected_only else WORKLOAD
    inputs = dict(
        plan=PLAN.format(created=datetime.now(UTC).isoformat(), build=build_info(), revision=revision),
        revision=revision,
        workload=workload,
        group="explicit" if with_rules else "original",
        instructions={task: RULES[task] for task in workload} if with_rules else {},
        limit=budget,
        viewer="Jordan Lee",
        mode="isolated saved profile",
        claude=claude,
    )
    raw = json.dumps(inputs)
    (out / "trial.json").write_text(raw)
    meta = dict(manifest, trial_sha256=sha256(raw.encode()).hexdigest())
    (out / "manifest.json").write_text(json.dumps(meta, indent=2))
    return inputs


def trial(
    root: Path,
    way: Path,
    out: Path,
    budget: Budget,
    selected_only: bool,
    with_rules: bool,
    *,
    ticket: str,
    manifest: dict[str, Any],
) -> None:
    if budget != "unlimited" and (not math.isfinite(budget) or budget <= 0):
        raise ValueError("explicit positive USD budget required")
    with TemporaryDirectory() as temp:
        base = Path(temp)
        plugin = base / "plugin"
        copy_files(
            root,
            plugin,
            [
                ".claude-plugin",
                ".mcp.json",
                "hooks",
                "scripts/dokimos",
                "skills",
                "lib",
                "uv.lock",
                "pyproject.toml",
            ],
        )
        site = base / "site"
        files = ["apps", "libs", "tools", "index.html", "tsconfig*.json", "vite.config.ts", "package.json"]
        copy_files(way, site, files)
        (site / "node_modules").symlink_to(way / "node_modules")
        index = site / "index.html"
        index.write_text(
            index.read_text().replace(
                "<head>",
                """<head>
        <script>if(window===top && !sessionStorage.started){
          sessionStorage.started='1'
          if(location.search!=='?control') sessionStorage.setItem('wayline.demoRole','Viewer')
        }</script>""",
            )
        )
        revision = fixture_revision(site)
        inputs = freeze_trial(
            out,
            manifest,
            revision=revision,
            budget=budget,
            selected_only=selected_only,
            with_rules=with_rules,
            claude=subprocess.check_output(["/usr/bin/claude", "--version"], text=True, timeout=30).strip(),
        )
        if build_info(plugin) != build_info():
            raise ValueError("plugin build mismatch")
        ready = subprocess.check_output(  # noqa: S603 - verified build
            [plugin / "scripts/dokimos", DATA, way, "--check"], text=True, timeout=60
        )
        if ready.strip() != "READY":
            raise ValueError("Run /dokimos:setup before paid trials")
        adapter = base / "acli"
        response = json.dumps(
            dict(fields=dict(summary=ticket.splitlines()[0], description=ticket, comment=[]))
        )
        adapter.write_text(
            "#!/usr/bin/python3\nimport sys\n"
            "if sys.argv[1:6]!=['jira','workitem','view','FLEET-104','--json']: sys.exit(1)\n"
            f"print({response!r})\n"
        )
        adapter.chmod(0o700)
        env = {**os.environ, "PATH": f"{base}:/usr/bin", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        with subprocess.Popen([site / "node_modules/.bin/vite"], cwd=site, env=env) as server:  # noqa: S603 - local Vite
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path="/usr/bin/chromium")
                    for suffix, label in [("?control", "Sign in to Haven Freight"), ("", "Devices")]:
                        page = browser.new_page()
                        page.goto("http://127.0.0.1:5173/devices" + suffix)
                        page.get_by_role("heading", name=label, exact=True).first.wait_for() if suffix else (
                            page.get_by_role("button", name="Account, Jordan Lee, Viewer").wait_for()
                        )
                        page.screenshot(path=out / ("signed-out.png" if suffix else "viewer.png"))
                        page.close()
                    browser.close()
                if server.poll() is not None:
                    raise ValueError("isolated server unavailable")
                for i, task in enumerate(WORKLOAD):
                    if task not in inputs["workload"]:
                        continue
                    app = base / f"app{i}"
                    copy_files(way, app, files)
                    private = app / ".dokimos"
                    private.mkdir(mode=0o700)
                    (private / "plans").mkdir(mode=0o700)
                    (private / "runs").mkdir(mode=0o700)
                    (private / "config.toml").write_text(
                        '[app]\nbase_url="http://127.0.0.1:5173"\n'
                        'allowed_hosts=["localhost:3100","localhost:3200","localhost:3300"]\n'
                        '[browser]\nexecutable_path="/usr/bin/chromium"\n'
                        '[[repos]]\nid="web"\nroot="."\nrole="frontend"\n'
                    )
                    for attempt in (1, 2):
                        folder = out / f"{i}-{attempt}"
                        folder.mkdir(mode=0o700)
                        if i == 2:
                            (private / "plans/selected.md").write_text(inputs["plan"])
                        home = base / f"viewer-{i}-{attempt}"
                        home.mkdir(mode=0o700)
                        viewer_login(app, home)
                        if server.poll() is not None:
                            raise ValueError("isolated server stopped")
                        shutil.copyfile(private / "config.toml", folder / "config.toml")
                        try:
                            result = session(
                                app,
                                plugin,
                                env,
                                task,
                                budget,
                                folder,
                                home,
                                site=site,
                                revision=revision,
                                instructions=inputs["instructions"].get(task, ""),
                            )
                        finally:
                            for sub in ("runs", "plans"):
                                shutil.move(private / sub, folder / sub)
                                (private / sub).mkdir(mode=0o700)
                        if server.poll() is not None:
                            raise ValueError("isolated server stopped")
                        budget = remaining(budget, result)
            finally:
                server.terminate()


def calls(events: list[dict[str, Any]]) -> dict[str, int | None]:
    tools = {}
    sizes = {}
    for event in events:
        for block in event.get("message", {}).get("content", []):
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and "__browser_" in block["name"]:
                tools[block["id"]] = block["name"]
            elif block.get("type") == "tool_result":
                content = block.get("content", [])
                text = content if isinstance(content, str) else "".join(c.get("text", "") for c in content)
                sizes[block["tool_use_id"]] = len(text.encode())
    refs = [ref for ref, name in tools.items() if name.endswith("__browser_snapshot")]
    return dict(
        browser_calls=len(tools),
        snapshots=len(refs),
        snapshot_bytes=sum(sizes[r] for r in refs) if all(r in sizes for r in refs) else None,
    )


FENCE = """import sys,json,shlex,re
cmd=json.load(sys.stdin)['tool_input']['command']
paths={'.dokimos/plans/selected.md','.dokimos/plans','.dokimos/runs'}
def parse(command):
    try: return shlex.split(command)
    except ValueError: sys.exit(2)
def metadata(command):
    if not re.fullmatch(r'''[a-zA-Z0-9 _./:%"'-]+''',command): return False
    args=parse(command)
    if not args: return False
    if args[0]=='ls' and len(args)>1 and args[1] in ('-l','-la','-ld','-ldA','-ald','-lad'):
        names=args[2:]
    elif args[0]=='stat':
        if command==cmd and args==['stat','-c','%F','.dokimos']: return True
        names=args[3:] if args[1:3] in (['-c','%F'],['-c','%F %n']) else args[1:]
    else: return False
    return names and all(n.removeprefix(sys.argv[2]+'/').rstrip('/') in paths for n in names)
prefix,flag,data=cmd.partition(" --record ")
if re.fullmatch(r'''[a-zA-Z0-9 _./:'"-]+''',prefix):
    args=parse(prefix)
    if len(args)==5 and args[:4]==[sys.argv[1],sys.argv[3],sys.argv[2],'report']:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}",args[4]): sys.exit(2)
        if flag and not re.fullmatch(r"'[{][^']*[}]'",data): sys.exit(2)
        sys.exit(0)
if all(metadata(c.strip()) for c in cmd.removesuffix(' 2>&1').split('&&')): sys.exit(0)
if not re.fullmatch(r'''[a-zA-Z0-9 _./:"'-]+''',cmd): sys.exit(2)
args=parse(cmd)
if len(args)<4 or args[0]!=sys.argv[1] or args[2]!=sys.argv[2] or args[1]!=sys.argv[3]: sys.exit(2)
if args[3] not in ('context','find','impact','trace','ticket','doctor'): sys.exit(2)
if '--paste' in args or any('..' in x or x.startswith('/home/') for x in args[4:]): sys.exit(2)
"""


def session(
    app: Path,
    plugin: Path,
    env: dict[str, str],
    task: str,
    budget: Budget,
    out: Path,
    home: Path,
    *,
    site: Path,
    revision: str,
    instructions: str = "",
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    if fixture_revision(site) != revision:
        raise ValueError("fixture revision changed")
    start = clock()
    mcp = {
        "mcpServers": {
            "dokimos": {
                "command": str(plugin / "scripts/dokimos"),
                "env": {"HOME": str(home), "PATH": env["PATH"]},
                "args": [str(DATA), str(app), "mcp"],
            }
        }
    }
    fence = plugin.parent / "fence.py"
    fence.write_text(FENCE)
    settings = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        dict(
                            type="command",
                            command=f"/usr/bin/python3 -IS {fence} {plugin}/scripts/dokimos {app} {DATA}",
                        )
                    ],
                }
            ]
        }
    }
    args = [
        "/usr/bin/claude",
        "-p",
        "/dokimos:" + task,
        "--append-system-prompt",
        "Deployment Evidence for this disposable Wayline fixture only. The trial runner verified "
        f"http://127.0.0.1:5173 serves the seeded application revision {revision}. "
        "This supplies no expected results, fix confirmation or permission to act."
        + (
            f"\n\nThe fictional user says in the current conversation\n“{instructions}”"
            if instructions
            else ""
        ),
        "--output-format",
        "stream-json",
        "--verbose",
        "--no-session-persistence",
        "--settings",
        json.dumps(settings),
        "--restricted",
        "--strict-mcp-config",
        "--mcp-config",
        json.dumps(mcp),
        "--plugin-dir",
        str(plugin),
        "--add-dir",
        str(plugin),
        "--permission-mode",
        "dontAsk",
        *([] if budget == "unlimited" else ["--max-budget-usd", str(budget)]),
        "--tools",
        "Read,Write,Edit,Bash",
        "--allowedTools",
        "Read",
        "Bash(stat *)",
        "Bash(ls *)",
        "Write(.dokimos/plans/**)",
        "Edit(.dokimos/plans/**)",
        "Write(.dokimos/runs/**)",
        "Edit(.dokimos/runs/**)",
        "mcp__dokimos",
        f"Bash({plugin}/scripts/dokimos *)",
    ]
    file = out / "events.jsonl"
    with file.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        proc = run(args, cwd=app, env=env, stdout=stream, timeout=1800)
    events = [json.loads(line) for line in read_regular(file, limit=128 * 1024 * 1024).splitlines()]
    if not events or events[-1].get("type") != "result":
        raise ValueError("stop: interrupted host")
    result: dict[str, Any] = events[-1]
    (out / "host.json").write_text(json.dumps(result))
    unchanged = fixture_revision(site) == revision
    (out / "usage.json").write_text(
        json.dumps(
            dict(
                task=task,
                complete=unchanged and proc.returncode == 0 and accounted_cost(result) is not None,
                instructions=instructions,
                revision=revision,
                **calls(events),
                limit=budget,
                seconds=clock() - start,
                response_bytes=len(result.get("result", "").encode()),
                turns=result.get("num_turns"),
                cost=result.get("total_cost_usd"),
                usage=result.get("usage"),
            ),
            indent=2,
        )
    )
    proc.check_returncode()
    if not unchanged:
        raise ValueError("fixture revision changed")
    return result
