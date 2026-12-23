"""Rules read from enums, validation guards, request URLs, labels and route guards, seen through the map."""

from contextlib import closing
from pathlib import Path

import pytest

from dokimos.codemap.sync import sync_repos
from dokimos.core.obligations import Obligation
from dokimos.store import codemap_store as store
from dokimos.store import db
from qa_apps import App, workspace

ROUTE = 'import { Page } from "./Page"\nexport const routes = <Route path="/page" element={<Page/>}/>\n'


def obligations(
    root: Path, files: dict[str, str], target: str = "/page", settings: str = ""
) -> list[Obligation]:
    """Everything the Obligation Inventory lists for one Page, wherever it places it."""
    config = workspace(root, App({"web/routes.tsx": ROUTE} | files, "", settings=settings))
    with closing(db.connect(root / ".dokimos/state.db")) as conn:
        sync_repos(conn, config.repos)
        found = store.read_inventory(conn, config, [target])
    return [*(o for page in found.pages for o in page.obligations), *found.general]


def texts(found: list[Obligation], kind: str = "rule") -> set[str]:
    return {o.text for o in found if o.kind == kind}


def page(body: str, params: str = "", before: str = "") -> dict[str, str]:
    return {"web/Page.tsx": f"{before}\nexport function Page({params}) {{ {body} }}\n"}


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (
            {
                "web/plans.ts": 'export enum Plan { Free = "free", Paid = "paid" }',
            }
            | page(
                "return <p>{plan === 0}</p>", "{ plan }: { plan: Plan }", 'import { Plan } from "./plans"'
            ),
            "Plan enum free|paid",
        ),
        (
            {
                "web/types.ts": 'export type Mode = "draft" | "live" | null',
                "web/index.ts": 'export * from "./types"',
            }
            | page("return <p>{mode}</p>", "{ mode }: { mode: Mode }", 'import { type Mode } from "./index"'),
            "Mode enum draft|live",
        ),
        (
            {
                "web/types.ts": 'const all = [{ role: "Admin", n: 1 }, { role: "Clerk", n: 2 }] as const\n'
                "export type Role = (typeof all)[number]['role']",
                "web/Page.tsx": 'import type { Role } from "./types"\ninterface Props { role: Role }\n'
                "export function Page({ role }: Props) { return <p>{role}</p> }",
            },
            "Role enum Admin|Clerk",
        ),
        (page("return <p>{size}</p>", '{ size }: { size?: "small" | "large" }'), "size enum small|large"),
        (
            page('const [tab, setTab] = useState<"open" | "done">("open"); return <p>{tab}</p>'),
            "tab enum open|done",
        ),
        (
            page('return <nav>{["All", "Open"].map(name => <button key={name}>{name}</button>)}</nav>'),
            "name enum All|Open",
        ),
        (
            page(
                "return <ul>{slots.map(slot => <button>{slot}</button>)}</ul>",
                before='import { slots } from "./s"',
            )
            | {"web/s.ts": "export const slots = ['early', 'late']"},
            "slot enum early|late",
        ),
        (
            page(
                'return <select aria-label="Sort order"><option value="">Choose</option>'
                "<option>Newest</option><option value='o'>Oldest first</option></select>"
            ),
            "Sort order enum Newest|Oldest first",
        ),
    ],
)
def test_fixed_values_become_enum_rules_with_seeds(
    tmp_path: Path, files: dict[str, str], expected: str
) -> None:
    found = obligations(tmp_path, files)
    assert expected in texts(found), texts(found)
    rule = next(o for o in found if o.text == expected)
    assert [s.case for s in rule.seeds][-1] == "invalid" and len(rule.seeds) == 3
    assert {s.status for s in rule.seeds} == {"UNCONFIRMED"}


@pytest.mark.parametrize(
    "files",
    [
        page("return <p>{x}</p>", "{ x }: { x: 'only' }"),
        page("return <p>{x}</p>", "{ x }: { x: 'one' | number }"),
        page("return <p>{x}</p>", "{ x }: { x: 'one' | string }"),
        page("const fonts = ['Arial', 'Inter']; load(fonts); return <p/>"),
        page("return <ul>{['a', other].map(n => <button>{n}</button>)}</ul>"),
        page("return <ul>{['a', 'b'].map(n => <li>{n}</li>)}</ul>"),
        page("return <select name='s'><option>One</option>{more}<option>Two</option></select>"),
        page("return <p>{x}</p>", "{ x }: { x: 'ab' | 'password=hunter2' }"),
        page("return <p>{x}</p>", "{ x }: { x: 'a|b' | 'c' }"),
        page("return <p>{x}</p>", "{ x }: { x: Pick<Row, 'id' | 'name'> }"),
        page("return <p>{x}</p>", "{ x }: { x: (kind: 'id' | 'name') => void }").copy()
        | page("const x: Record<'id' | 'name', string> = load(); return <p>{x}</p>"),
    ],
)
def test_open_or_private_value_lists_state_no_enum(tmp_path: Path, files: dict[str, str]) -> None:
    assert not [text for text in texts(obligations(tmp_path, files)) if " enum " in text]


def test_type_beside_a_value_of_the_same_name_leaves_its_import_linked(tmp_path: Path) -> None:
    files = {
        "web/role.ts": "export const Role = { A: 'a', B: 'b' } as const\nexport type Role = 'a' | 'b'",
        "web/Page.tsx": 'import { Role } from "./role"\nexport function Page() { return <p>{Role.A}</p> }',
    }
    config = workspace(tmp_path, App({"web/routes.tsx": ROUTE} | files, ""))
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, config.repos)
        assert store.warnings(conn, ["web"]) == ()


def test_csharp_enum_reaches_the_request_that_uses_it(tmp_path: Path) -> None:
    files = page('return <button onClick={() => fetch("/api/orders", { method: "POST" })}>Go</button>') | {
        "api/Speed.cs": "public enum Speed { Slow = 1, Fast }",
        "api/Orders.cs": """public class OrderRequest { [Required] public string Code { get; set; }
  public Speed? Speed { get; set; } }
[Route("api/orders")]
public class OrdersController : ControllerBase {
  [HttpPost] public IActionResult Create(OrderRequest request) { return Ok(); }
}""",
    }
    found = obligations(tmp_path, files)
    assert "Speed enum Slow|Fast" in texts(found), texts(found)
