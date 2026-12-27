"""Small offline application with two shared pages and an unrelated page."""

import contextlib
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
from functools import partial
from pathlib import Path

from dokimos.codemap import trace
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.obligations import InventoryLimits, ObligationInventory
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.surface import cli, map_lookup

SOURCES = {
    "web/routes.tsx": """
import { Orders } from "./Orders"
import { Invoices } from "./Invoices"
const routes = <Route path="/orders" element={<Orders/>}/>
const other = useRoutes([{path:"/invoices",element:<Invoices/>},{path:"/other",Component:Other}])
export function Other() { return <div/> }
const lazy = import(prefix + file)
""",
    "web/Orders.tsx": """import { StatusBadge as Badge } from "./Badge"
export const Orders = () => <Badge/>""",
    "web/Invoices.tsx": """import { StatusBadge } from "./Badge"
export function Invoices() {return <StatusBadge/>}""",
    "web/Badge.tsx": """import {useOrderStore} from "./store"
export function StatusBadge(){
 const store = useOrderStore()
 const state = useQuery(StatusDocument)
 const active = useFeatureFlag("preview")
 const query = searchParams.get("tab")
 const recent = localStorage.getItem("last")
 const form = z.object({note: z.string().min(2).max(20).regex(/abc/)})
 if (active) fetch("/api/status")
 return <span>{store.count}</span>
}""",
    "web/store.ts": "export const useOrderStore = () => ({count: 1})",
    "web/status.graphql": """
query Status($filter: StatusInput!) { status(filter: $filter) }
mutation Save { save }
subscription Watch { changed }
input StatusInput { code: State! note: String }
enum State { OPEN CLOSED }
""",
    # The query goes through a mediator, so only the request type links it to its handler and rules.
    "api/Status.cs": """[Authorize][ExtendObjectType(OperationTypeNames.Query)]
class Queries {
  public Task GetStatusAsync(StatusInput filter) {
    if (filter == null) throw new Exception();
    return mediator.Send(new StatusRequest());
  }
}
class StatusHandler : IRequestHandler<StatusRequest, string> {}
class StatusValidator : AbstractValidator<StatusRequest> {
    public StatusValidator() {RuleFor(x => x.Code).NotEmpty().MaximumLength(8);}
}
[Route("api")]
class StatusController {
 [HttpGet("status")] public string Current() => "ok";
}""",
    "specs/main.spec.ts": """
test("form", async () => {
 await page.goto('/orders?private')
 await page.getByTestId('add-line').click()
 await page.frameLocator('#form').getByRole('button', { name: 'Save' }).click()
 await page.locator('[data-testid="note"]').fill('sample')
})
test("other", async () => {await page.getByTestId("unbound").click()})
""",
}


def workspace(root: Path) -> WorkspaceConfig:
    for name, data in SOURCES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    folder = root / ".dokimos"
    folder.mkdir(mode=0o700, exist_ok=True)
    config = folder / "config.toml"
    config.write_text(
        '[app]\nbase_url="https://app.example.test"\n[jira]\nproject_key="PROJ"\n'
        'acceptance_criteria_field="customfield_10000"\n'
        + "".join(
            f'[[repos]]\nid="{name}"\nroot="{root / name}"\nrole="{role}"\n'
            for name, role in (("web", "frontend"), ("api", "backend"), ("specs", "tests"))
        )
    )
    return load_config(config)


def read_inventory(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    targets: list[str],
    *,
    pages: int = 25,
    limits: InventoryLimits = InventoryLimits(),  # noqa: B008 - frozen value
) -> ObligationInventory:
    query = store.DossierQuery(targets, pages=pages, packet=False, inventory=limits)
    return store.read_dossier(conn, cfg, query).inventory


def fixture_git(root: Path, *args: str) -> str:
    # Isolate the fixture from user hooks, signing and configuration.
    git = shutil.which("git")
    assert git
    if not (root / ".git").exists():
        for folder in ("objects", "refs"):
            (root / ".git" / folder).mkdir(parents=True)
        (root / ".git/HEAD").write_text("ref: refs/heads/main\n")
    env = {
        "HOME": str(root),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_DIR": str(root / ".git"),
        "GIT_WORK_TREE": str(root),
    }
    return subprocess.check_output(  # noqa: S603 - fixed fixture arguments
        [git, "-c", "user.name=Tester", "-c", "user.email=qa@example.test", *args],
        cwd=root,
        env=env,
        text=True,
        timeout=5,
    ).strip()


def history(root: Path) -> None:
    fixture_git(root, "add", "Orders.tsx")
    fixture_git(root, "commit", "-m", "PROJ-123 change")


def grow_chain(database: Path, *, links: int = 1) -> None:
    """Put 9,000 components behind the /other Page, where each one renders the next `links`."""
    first = 100_000

    def component(i: int, name: str) -> dict[str, object]:
        refs = [("render", f"Link{j}") for j in range(i + 1, min(i + 1 + links, 9000))]
        return {"kind": "component", "name": name, "line": 1, "refs": refs}

    with contextlib.closing(db.connect(database)) as conn:
        page = conn.execute("SELECT node_id FROM code_nodes WHERE name='Other'").fetchone()[0]
        ids = [page, *range(first, first + 9000)]
        conn.executemany(
            "INSERT INTO code_nodes(node_id,repo_id,rel_path,kind,name,terms,attrs) "
            "VALUES(?,'web','routes.tsx','component',?,?,?)",
            (
                (
                    first + i,
                    f"Link{i}",
                    f"link {i}",
                    json.dumps(component(i, f"Link{i}"), separators=(",", ":")),
                )
                for i in range(9000)
            ),
        )
        conn.executemany(
            "INSERT INTO code_edges VALUES(?,?,'render')",
            ((src, dst) for i, src in enumerate(ids) for dst in ids[i + 1 : i + 1 + links]),
        )
        # A link counts as evidence only when the source of the component names its target.
        refs = json.dumps([("render", f"Link{j}") for j in range(links)])
        conn.execute(
            "UPDATE code_nodes SET attrs=json_set(attrs,'$.refs',json(?)) WHERE node_id=?", (refs, page)
        )
        conn.commit()


def still() -> float:
    """Stop time, so no lookup reaches its time limit however slow the machine is."""
    return 0.0


lookup = partial(map_lookup.lookup, clock=still)
explain = partial(trace.explain, budget=trace.Budget(clock=still))
proof = partial(trace.proof, budget=trace.Budget(clock=still))


def launch(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the real command, with its real time limits."""
    return subprocess.run(  # noqa: S603 - run the local test entry point
        [Path(sys.executable).with_name("dokimos"), *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=5,
    )


def command_reads(suffix: str, *args: str) -> tuple[str, list[str]]:
    """Count file opens in a child process so the audit hook ends with the command."""
    probe = """import json, sys
from dokimos.surface.cli import main
reads = []
def count(event, args):
    if event == "open" and str(args[0]).endswith(sys.argv[1]):
        reads.append(str(args[0]))
sys.addaudithook(count)
status = main(argv=sys.argv[2:])
print(json.dumps(reads))
sys.exit(status)
"""
    cmd = [sys.executable, "-c", probe, suffix, *args]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)  # noqa: S603 - this interpreter
    assert result.returncode == 0, result.stdout + result.stderr
    output, _, reads = result.stdout.rstrip().rpartition("\n")
    return output, json.loads(reads)


def command(root: Path, *args: str) -> str:
    """Run a non-interactive CLI command in this process with a still clock."""
    if threading.current_thread() is not threading.main_thread():
        result = launch(root, *args)
        assert result.returncode == 0, result.stderr
        return result.stdout
    out, err = io.StringIO(), io.StringIO()
    with contextlib.chdir(root), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            status: object = cli.main(argv=args, clock=still)
        except SystemExit as stop:
            status = stop.code
    assert status == 0, err.getvalue()
    return out.getvalue()


def noisy_workspace(root: Path) -> WorkspaceConfig:
    config = workspace(root)
    web = root / "web"
    (web / "Layout.tsx").write_text("export function Layout(){ return <div/> }")
    (web / "Utility.ts").write_text("export function Utility(){}")
    (web / "Twin.tsx").write_text("export function StatusBadge(){return <span/>}")
    orders = web / "Orders.tsx"
    orders.write_text(
        'import { Layout } from "./Layout"; import {Utility} from "./Utility";\n'
        + orders.read_text().replace("<Badge/>", "<><Layout/><Badge/>{Utility()}</>")
    )
    with (web / "routes.tsx").open("a") as routes:
        for i in range(6):
            name = f"View{i}"
            routes.write(
                f'import {{ {name} }} from "./{name}";\n<Route path="/extra{i}" element={{<{name}/>}}/>\n'
            )
            (web / f"{name}.tsx").write_text(
                'import {Layout} from "./Layout";' + f"export const {name}=()=> <Layout/>"
            )
        routes.write('import {Side} from "./Side";\n<Route path="/side" element={<Side/>}/>\n')
        routes.write('import {Broken} from "./Broken";\n<Route path="/broken" element={<Broken/>}/>\n')
    (web / "Side.tsx").write_text(
        'import {Utility} from "./Utility"; export function Side(){Utility();'
        'return <input name="secretField" required/>}'
    )
    (web / "Broken.tsx").write_text(
        'import {StatusBadge} from "./Missing"; export const Broken=()=> <StatusBadge/>'
    )
    invoices = web / "Invoices.tsx"
    invoices.write_text(
        invoices.read_text().replace("<StatusBadge/>", '<><StatusBadge/><input name="own" required/></>')
    )
    (root / "api/Unrelated.cs").write_text("class OtherValidator : AbstractValidator<OtherRequest> {}")
    return config


_PEAK = """
import re, sys
from contextlib import closing
from pathlib import Path
from dokimos.codemap.sync import sync_repos
from dokimos.core.config import load_config
from dokimos.store import db
warm, cfg = (load_config(Path(p) / ".dokimos/config.toml") for p in sys.argv[1:])
def kib(field):
    return int(re.search(field + r":\\s+(\\d+) kB", Path("/proc/self/status").read_text())[1])
with closing(db.connect(Path(sys.argv[1]) / "peak.db")) as conn:
    sync_repos(conn, warm.repos, full=True)
before = kib("VmRSS")
with closing(db.connect(Path(sys.argv[2]) / "peak.db")) as conn:
    parsed = sync_repos(conn, cfg.repos, full=True).parsed
print(parsed, (kib("VmHWM") - before) * 1024)
"""


def sync_peak(root: Path, warm: Path) -> tuple[int, int]:
    """Parsed files and the rise in peak bytes for one full sync in a new process.

    The small `warm` workspace is synced first, so parsers and imports are not counted.
    """
    out = subprocess.check_output([sys.executable, "-c", _PEAK, warm, root], text=True)  # noqa: S603 - fixed local script
    parsed, peak = map(int, out.split())
    return parsed, peak
