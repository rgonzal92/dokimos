"""Rules read from enums, validation guards, request URLs, labels and route guards, seen through the map."""

import time
from contextlib import closing
from pathlib import Path

import pytest

from dokimos.codemap.sync import sync_repos
from dokimos.core.obligations import Obligation
from dokimos.store import codemap_store as store
from dokimos.store import db
from qa_apps import RECOVERY, App, workspace
from sample_code import command, read_inventory

ROUTE = 'import { Page } from "./Page"\nexport const routes = <Route path="/page" element={<Page/>}/>\n'


def obligations(
    root: Path, files: dict[str, str], target: str = "/page", settings: str = ""
) -> list[Obligation]:
    """Everything the Obligation Inventory lists for one Page, wherever it places it."""
    config = workspace(root, App({"web/routes.tsx": ROUTE} | files, "", settings=settings))
    with closing(db.connect(root / ".dokimos/state.db")) as conn:
        sync_repos(conn, config.repos)
        found = read_inventory(conn, config, [target])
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


def checked(source: str) -> dict[str, str]:
    """A Page whose rules live in the helper it calls."""
    name = source.removeprefix("export ").split()[1].partition("(")[0]
    return page(f"return <p>{{{name}(value)}}</p>", before=f'import {{ {name} }} from "./check"') | {
        "web/check.ts": source
    }


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "export function check(value: unknown): value is number {\n"
            "  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && 60 >= value\n}",
            {"value int", "value min 1", "value max 60"},
        ),
        (
            "export const parseShare = (value: string) => {\n  const share = Number(value)\n"
            "  return /^\\d+$/.test(value) && share >= 0 && share < 40.5 ? share : null\n}",
            {"value regex /^\\d+$/", "share min 0", "share LessThan 40.5"},
        ),
        (
            "export function check(order: Order) {\n"
            "  if (order.seats < 1 || order.seats > 8) throw new RangeError('x')\n"
            "  if (!/^[A-Z]{3}$/.test(order.code)) { throw new Error('y') }\n}",
            {"seats min 1", "seats max 8", "code regex /^[A-Z]{3}$/"},
        ),
        (
            "export function check(start: Date) {\n"
            "  if (start < new Date('2026-01-01')) throw new Error('early')\n}",
            {"start min 2026-01-01"},
        ),
        (
            "export function check({ amount }: Order) {\n  const late = amount - used >= 5\n"
            "  if (!(amount <= 90)) throw new Error('x')\n  return late\n}",
            {"late when amount - used >= 5", "amount max 90"},
        ),
        (
            "export function parsePage(value: string) {\n  const page = Number(value)\n"
            "  if (page < 1) return null\n  if (page > 99) return undefined\n  return page\n}",
            {"page min 1", "page max 99"},
        ),
        (
            "export function isValidSize(size: number) {\n  if (size < 1) return false\n"
            "  return size <= 12\n}",
            {"size min 1", "size max 12"},
        ),
        ("export const validShare = (share: number) => share > .5", {"share GreaterThan 0.5"}),
        (
            "export function check(qty: number) {\n"
            "  try { if (qty < 5) throw new Error('x') } catch (error) { report(error); throw error }\n}",
            {"qty min 5"},
        ),
        ("export function check(qty: number) { if (qty < 1) throw Error('bad') }", {"qty min 1"}),
        ("export function check(qty: number) { if (qty < 1) { throw RangeError('bad') } }", {"qty min 1"}),
        (
            "export function note(due: Date) { const late = due > new Date('2024-01-01'); return late }",
            {"late when due > 2024-01-01"},
        ),
        ("export function parseSize(size: number) { return size <= 9 ? size : undefined }", {"size max 9"}),
        (
            "export function isValidRow(row: Row) { return !!row && isOpen(row) && (row.size >= 2) }",
            {"size min 2"},
        ),
        ("export function isSeat(seat: any): seat is Seat { return seat > 0 }", {"seat GreaterThan 0"}),
    ],
)
def test_validation_helpers_state_their_limits(tmp_path: Path, source: str, expected: set[str]) -> None:
    assert texts(obligations(tmp_path, checked(source))) == expected


@pytest.mark.parametrize(
    "source",
    [
        "export function overdue(days: number) { return days > 30 }",
        "export function overdue(days: number) { return days > 30 ? 'late' : null }",
        "export function overdue(days: number) { if (days > 30) return null; return days }",
        "export function check(value: number) { if (value < 1 && strict) throw new Error('x') }",
        "export function check(value: number) { if (strict) { if (value < 1) throw new Error('x') } }",
        "export function check(value: number) { if (strict) a(); else if (value < 1) throw new Error('x') }",
        "export function check(value: number) { if (old) return value; if (value < 1) throw new Error('x') }",
        "export function check(value: number) { if (trusted) return true; return value >= 1 && value <= 9 }",
        "export function check(value: number) { if (strict) { return value >= 1 } return true }",
        "export function check(value: number) { if (value < LOW) throw new Error('x') }",
        "export function check(value: number) { value = next(); if (value < 1) throw new Error('x') }",
        "export function check(url: string) { const found = load(url); if (found < 1) throw new Error('x') }",
        "export function check(response: Response) { if (response.status >= 400) throw new Error('x') }",
        "export function check(value: number) { if (value < 1) throw new Error('x')\n"
        "  if (value < 5) throw new Error('y') }",
        "export function check(value: string) { return /Android/.test(value) }",
        "export function check(value: number) { return other(value) || value >= 1 }",
        "export function check(rows: Row[]) { const some = rows.length > 0; return some }",
        # The answer is a message, so `null` accepts the input.
        "export const checkAge = (age: number) => age < 18 ? 'Too young' : null",
        "export function checkAge(age: number, text: string) { return age < 18 ? text : null }",
        "export function checkAge(age: number) { return age < 18 ? `Too young: ${age}` : null }",
        "export function validateQty(qty: number) { if (qty >= 5) return null; return 'Too few' }",
        "export function validateQty(qty: number, no: string) { if (qty >= 5) return null; return no }",
        "export function validateQty(qty: number) { if (qty >= 5) return null; return TOO_FEW }",
        "export function validateQty(qty: number) { if (qty >= 5) return false; return 'Too few' }",
        "export function validateQty(qty: number) { return qty < 5 && 'Too few' }",
        "export function validateQty(qty: number) { return qty < 5 && new Error('Too few') }",
        "export function validationError(qty: number) { return qty < 5 }",
        "export function isTooLow(qty: number) { return Number.isInteger(qty) && qty < 5 }",
        "export function checkOverdue(days: number) { return days > 30 }",
        "export function checkOverdue(days: number) { return days > 30 ? true : false }",
        "export function checkOverdue(days: number) { if (days < 30) return false; return true }",
        "export function check(qty: number) { try { if (qty < 5) throw new Error('x') } catch { log() } }",
        "export function check(qty: number) { try { if (qty < 5) throw new Error('x') }\n"
        "  catch (error) { onClose(() => { throw error }) } }",
        "export function check(text: string) { if (!/^token=\\w+$/.test(text)) return load(text) }",
        # Each accepts 5 or more, or leaves the direction open.
        "export function validateQty(qty: number) { return qty < 5 && t('qty.tooLow') }",
        "export function validateQty(qty: number) { return qty < 5 && TOO_LOW }",
        "export function validateQty(qty: number) { return qty < 5 && errors.low }",
        "export function validateQty(qty: number) { return qty < 5 ? t('x') : false }",
        "export function validateQty(qty: number) { return qty < 5 ? TOO_LOW : false }",
        "export function validateQty(qty: number) { if (qty >= 5) return false; return t('x') }",
        "export function validateQty(qty: number) { if (qty >= 5) return false; return TOO_LOW }",
        "export function validateQty(qty: number) { if (qty >= 5) return false; return { error: t('x') } }",
        "export function validateQty(qty: number) { if (qty >= 5) return false; show(qty) }",
        "export function validateQty(qty: number) { if (qty >= 5) return false; if (a) return; return true }",
        "export function parseError(qty: number) { return qty < 5 ? qty : null }",
        "export function parseQty(qty: number) { if (qty >= 5) return null; return t('x') }",
        "export function isOverdue(days: number): days is Late { return days > 30 }",
        "export function isLow(qty: any): qty is InvalidQty { return qty < 5 }",
        "export function isQty(qty: any): qty is Qty { return qty < 5 ? false : true }",
        "export function check(qty: number) { if (qty >= 5) throw redirect('/next') }",
        "export function check(qty: number) { if (qty >= 5) throw DONE }",
        "export function check(qty: number) { if (qty >= 5) throw new Response('ok') }",
        "export function check(qty: number) { if (qty < 5) { if (old) return qty; throw new Error('x') } }",
        "export function check(qty: number) { if (old) return; if (qty < 5) throw new Error('x') }",
        "export function check(qty: number) { if (old) return null; if (qty < 5) throw new Error('x') }",
        "export function check(qty: number) { qty++; if (qty < 5) throw new Error('x') }",
        "export function check(row: Row) { row.qty = 7; if (row.qty < 5) throw new Error('x') }",
        "export function check(qty: number) {\n"
        "  try { if (qty < 5) throw new Error('x') } catch (e) { if (a) throw e } }",
        "export function check(qty: number) {\n"
        "  try { if (qty < 5) throw new Error('x') } finally { return qty } }",
    ],
)
def test_unclear_guards_state_no_limit(tmp_path: Path, source: str) -> None:
    assert texts(obligations(tmp_path, checked(source))) == set()


def test_form_handler_limits_come_from_the_error_it_shows(tmp_path: Path) -> None:
    body = """const [seats, setSeats] = useState(1)
  function save() { if (seats < 2 || seats > 9) return setError("Choose 2 to 9 seats"); send(seats) }
  return <button onClick={save}>Save</button>"""
    found = obligations(tmp_path, page(body))
    assert texts(found) == {"seats min 2", "seats max 9"}
    low = next(o for o in found if o.text == "seats min 2")
    assert [(s.case, s.value) for s in low.seeds] == [("below", "1"), ("min", "2")]


@pytest.mark.parametrize(
    "shown",
    ["setErrors({ seats: 'Too few seats' })", "setErrors({ seats: 'Too few seats', form: `Check the form` })"]
    + [
        "setError('seats', { message: 'Too few seats' })",
        "form.setError('seats', {message: \"Too few seats\"})",
    ],
)
def test_an_error_object_with_written_out_sentences_refuses(tmp_path: Path, shown: str) -> None:
    body = f"""const [seats, setSeats] = useState(1)
  function save() {{ if (seats < 1) {{ {shown}; return }} send(seats) }}
  return <button onClick={{save}}>Save</button>"""
    assert texts(obligations(tmp_path, page(body))) == {"seats min 1"}


@pytest.mark.parametrize(
    "clear",
    ['setError("")', "setError(null)", "setError()", "setErrors({ seats: '' })", "setFailedError(false)"]
    + ["setErrors(prev => ({ ...prev, seats: '' }))", "setErrors(prev => null)", "setErrors(new Set())"]
    + ["setErrors(({ seats, ...rest }) => rest)", "setError(NONE)", "setError(t('ok'))", "setError('idle')"]
    + ["setErrors({})", "setErrors({ ...errors, seats: 'Too few seats' })", "setErrors({ seats: NONE })"]
    + ["setErrors({ form: 'Too few seats', seats: '' })", "setError('seats', { message: '' })"]
    + ["setErrors({ form: 'Too few seats', seats: null })", "setErrors({ form: 'Too few seats', seats })"]
    + ["setErrors({ seats: undefined })", "if (old) setError('Choose more seats')"],
)
def test_a_branch_that_clears_the_error_accepts_the_input(tmp_path: Path, clear: str) -> None:
    body = f"""const [seats, setSeats] = useState(1)
  function save() {{ if (seats >= 100) {{ {clear}; return }} send(seats) }}
  return <button onClick={{save}}>Save</button>"""
    assert texts(obligations(tmp_path, page(body))) == set()


@pytest.mark.parametrize(
    ("limit", "seeds"),
    [
        ("export const validShare = (share: number) => share >= .5", [("below", "-0.5"), ("min", "0.5")]),
        (
            "export function f(due: Date) { const late = due > new Date('2024-01-01'); return late }",
            [("max", "2024-01-01"), ("above", "2024-01-02")],
        ),
    ],
)
def test_every_stated_limit_suggests_values(tmp_path: Path, limit: str, seeds: list[tuple[str, str]]) -> None:
    (found,) = (o for o in obligations(tmp_path, checked(limit)) if o.kind == "rule")
    assert [(s.case, s.value) for s in found.seeds] == seeds


def test_a_long_condition_never_stops_the_sync(tmp_path: Path) -> None:
    terms = " || ".join(f"seats == {n}" for n in range(1_500))
    total = " + ".join(["seats"] * 1_500)
    kinds = " | ".join(f'"k{n}"' for n in range(1_500))
    script = f"""export function check(seats: number, kind: {kinds}) {{
  if (seats < 1 || {terms}) throw new Error("x")
  const late = {total} > 5
  return {terms}
}}"""
    files = checked(script) | {
        "api/Orders.cs": f"""[Route("api/orders")]
public class OrdersController : ControllerBase {{
  [HttpPost] public IActionResult Create(int seats) {{ if (seats < 1 || {terms}) return BadRequest(); }}
}}"""
    }
    assert "seats min 1" in texts(obligations(tmp_path, files))
    assert "seats min 1" in texts(obligations(tmp_path / "api", files, "/api/orders"))


def test_deeply_nested_code_is_read_in_bounded_time(tmp_path: Path) -> None:
    ifs, tries = "if (seats > 1) { " * 4_000, "try { " * 4_000
    files = checked(
        "export function check(seats: number) { if (seats < 1) throw new Error('x');\n"
        f"  {ifs} go() {'}' * 4_000}\n  {tries} go() {'} catch { }' * 4_000} }}"
    ) | {
        "api/Orders.cs": f"""[Route("api/orders")]
public class OrdersController : ControllerBase {{
  [HttpPost] public IActionResult Create(int seats) {{ {ifs} Go(); {"}" * 4_000} return Ok(); }}
}}"""
    }
    start = time.perf_counter()
    assert "seats min 1" in texts(obligations(tmp_path, files))
    assert time.perf_counter() - start < 10


def test_csharp_limit_after_an_early_success_is_not_stated(tmp_path: Path) -> None:
    files = page('return <button onClick={() => fetch("/api/orders", { method: "POST" })}>Go</button>') | {
        "api/Orders.cs": """[Route("api/orders")]
public class OrdersController : ControllerBase {
  [HttpPost] public IActionResult Create(OrderRequest request) {
    if (request.Age < 18) return BadRequest();
    if (request.Trusted) return Ok();
    if (request.Seats > 8) return BadRequest();
    return Ok();
  }
}""",
    }
    assert texts(obligations(tmp_path, files)) == {"Age min 18"}


def test_named_limits_belong_to_the_function_that_declares_them(tmp_path: Path) -> None:
    body = """function open(row) { const old = row.days > 9; return old }
  return <ul>{rows.map(row => {
    const late = row.days - grace >= 5; return <li key={row.id}>{late}</li>
  })}</ul>"""
    found = sorted((o for o in obligations(tmp_path, page(body)) if o.kind == "rule"), key=lambda o: o.text)
    assert [o.text for o in found] == ["late when row.days - grace >= 5", "old when row.days > 9"]
    late = found[0]
    assert [(s.case, s.value) for s in late.seeds] == [("below", "4"), ("min", "5")]


def test_csharp_action_limits_come_from_its_refusals(tmp_path: Path) -> None:
    files = page('return <button onClick={() => fetch("/api/orders", { method: "POST" })}>Go</button>') | {
        "api/Orders.cs": """[Route("api/orders")]
public class OrdersController : ControllerBase {
  [HttpPost] public IActionResult Create(OrderRequest request, int page) {
    if (request.StartsOn < new DateOnly(2026, 1, 1)) throw new ArgumentException("early");
    if (request.Seats < 1 || request.Seats > 8 || 0.5m > request.Share) { return BadRequest(); }
    if (!Regex.IsMatch(request.Code, @"^[A-Z]{3}$")) return BadRequest();
    if (page <= 0) return BadRequest();
    if (request.Age < 18 && strict) return Forbid();
    if (total > 90) return BadRequest();
    if (request.Size > 7) { Log(request); }
    if (strict) { if (request.Depth > 7) return BadRequest(); }
    return Ok();
  }
}""",
    }
    found = obligations(tmp_path, files)
    assert texts(found) == {
        "StartsOn min 2026-01-01",
        "Seats min 1",
        "Seats max 8",
        "Share min 0.5",
        "Code regex ^[A-Z]{3}$",
        "page GreaterThan 0",
    }
    start = next(o for o in found if o.text.startswith("StartsOn"))
    assert [(s.case, s.value) for s in start.seeds] == [("below", "2025-12-31"), ("min", "2026-01-01")]


API_PAGE = page('return <button onClick={() => fetch("/api/orders", { method: "POST" })}>Go</button>')


def action(body: str, params: str = "OrderRequest request", more: str = "") -> dict[str, str]:
    """A Page whose request reaches one C# action."""
    source = f"""{more}
[Route("api/orders")]
public class OrdersController : ControllerBase {{
  [HttpPost] public IActionResult Create({params}) {{ {body} }}
}}"""
    return API_PAGE | {"api/Orders.cs": source}


@pytest.mark.parametrize(
    ("params", "body", "expected"),
    [
        (
            "string code, string? note, int[] ids, List<int> rows, Box box",
            "if (code.Length > 8 || note.Length > 90 || ids.Length > 3 || rows.Count > 4 || box.Length > 7)"
            " return BadRequest(); return Ok();",
            {"code max 8", "note max 90", "ids max 3", "rows max 4", "Length max 7"},
        ),
        ("int seats", "if (seats <= 8) return StatusCode(200); return BadRequest();", set()),
        ("int seats", "if (seats <= 8) return StatusCode(StatusCodes.Status201Created);", set()),
        ("int seats", "if (seats <= 8) return StatusCode(result);", set()),
        ("int seats", "if (seats > 8) return StatusCode(422, seats); return Ok();", {"seats max 8"}),
        (
            "int seats, bool trusted",
            "if (seats < 5) { if (trusted) return Ok(); return BadRequest(); } return Ok();",
            set(),
        ),
        ("int seats", "seats++; if (seats < 5) return BadRequest(); return Ok();", set()),
        ("int seats", "--seats; if (seats < 5) return BadRequest(); return Ok();", set()),
        ("int seats", "Fix(ref seats); if (seats < 5) return BadRequest(); return Ok();", set()),
        ("int seats", "Read(out seats); if (seats < 5) return BadRequest(); return Ok();", set()),
        ("int seats, int a", "(seats, a) = Two(); if (seats < 5) return BadRequest(); return Ok();", set()),
        (
            "Box box",
            "box.Size += 2; if (box.Size < 5 || box.Age < 6) return BadRequest(); return Ok();",
            {"Age min 6"},
        ),
        ("int seats", "if (seats < 5) throw Done; return Ok();", set()),
        ("int seats", "if (seats < 5) return BadRequest(); else return Ok();", {"seats min 5"}),
        (
            "int seats",
            "if (seats > 8) return StatusCode(StatusCodes.Status400BadRequest); return Ok();",
            {"seats max 8"},
        ),
    ],
)
def test_csharp_limits_name_the_input_and_its_direction(
    tmp_path: Path, params: str, body: str, expected: set[str]
) -> None:
    assert texts(obligations(tmp_path, action(body, params))) == expected


def test_csharp_enum_is_found_behind_plain_classes_and_action_parameters(tmp_path: Path) -> None:
    enums = {
        "api/Enums.cs": "public enum Speed { Slow, Fast }\npublic enum Size { Small, Large }\n"
        "public enum Tone { Warm, Cold }"
    }
    plain = "public class OrderRequest { public Speed? Speed { get; set; } public string Code { get; set; } }"
    files = action("return Ok();", "OrderRequest request, Size? size, [FromQuery] List<Tone> tones", plain)
    found = texts(obligations(tmp_path, files | enums))
    assert found == {"Speed enum Slow|Fast", "Size enum Small|Large", "Tone enum Warm|Cold"}


def test_a_csharp_refusal_names_the_condition_that_refuses(tmp_path: Path) -> None:
    body = """if (seats <= 8) { Save(); } else { throw new E(); }
    if (seats == 0) { Save(); } else if (seats > 90) { return Conflict(); }
    return Ok();"""
    assert conditions(obligations(tmp_path, action(body, "int seats"))) == {
        "blocks if !(seats <= 8)",
        "blocks if seats > 90",
    }


@pytest.mark.parametrize(
    ("values", "shown"),
    [
        (("db.office.test", "cache.office.test"), False),
        (("10.0.0.12", "10.0.0.13"), False),
        (("555-0134", "(555) 010 0199"), False),
        (("Call 020 7946 0958", "555 010 0199"), False),
        (("North Quay", "Past 10 min"), True),
        (("2026-01-01", "2026-02-01"), True),
        (("10", "250"), True),
        (("db1.office.test", "10.0.0.5"), False),
        (("db1.office.test.", "10.0.0.5."), False),
        (("555-010-0142", "555 010 0199"), False),
        (("db1.east.acme", "db2.east.acme"), False),
        (("555-1234", "555-1235"), False),
        (("orders.read", "orders.write"), True),
        (("orders.items.read", "orders.items.write"), True),
        ((".pdf", ".csv"), True),
        (("Node.js", "Vue.js"), True),
        (("orders.private", "orders.test", "orders.home"), True),
        (("2026.01.02", "2026.01.03"), True),
        (("2023-2024", "2024-2025"), True),
        (("1000 - 4999", "5000 - 9999"), True),
        (("1000-4999", "5000-9999"), True),
        (("1-500", "501-1000"), True),
        (("5001-10000", "10001-50000"), True),
        (("0-100000", "100001-500000"), True),
        (("6123-4567", "555-0142000"), False),
        (("0-123456", "10-5550142"), False),
        (("31-12-2026", "01.02.2026"), True),
    ],
)
def test_listed_values_that_name_a_host_or_a_number_to_call_are_withheld(
    tmp_path: Path, values: tuple[str, ...], shown: bool
) -> None:
    union = page("return <p>{x}</p>", "{ x }: { x: " + " | ".join(f"'{v}'" for v in values) + " }")
    options = "".join(f"<option>{value}</option>" for value in values)
    select = page(f"return <select name='x'>{options}</select>")
    expected = {"x enum " + "|".join(values)} if shown else set()
    assert texts(obligations(tmp_path / "a", union)) == expected
    assert texts(obligations(tmp_path / "b", select)) == expected


@pytest.mark.parametrize("end", ["internal", "corp", "lan", "local", "com", "io", "co.uk", "example"])
def test_a_listed_host_is_withheld_under_every_common_ending(tmp_path: Path, end: str) -> None:
    files = page("return <p>{x}</p>", f"{{ x }}: {{ x: 'fast' | 'depot.{end}' }}")
    assert texts(obligations(tmp_path, files)) == {"x enum fast|?"}


@pytest.mark.parametrize("hidden", ["db1.office.test", "password=hunter2", "a|b", "555-010-0142"])
def test_a_withheld_value_leaves_a_mark_among_the_others(tmp_path: Path, hidden: str) -> None:
    files = page("return <p>{x}</p>", f"{{ x }}: {{ x: 'fast' | '{hidden}' | 'slow' }}")
    (found,) = (o for o in obligations(tmp_path, files) if o.kind == "rule")
    assert found.text == "x enum fast|?|slow"
    assert [(s.case, s.value) for s in found.seeds] == [("valid:fast", "fast"), ("valid:slow", "slow")]


@pytest.mark.parametrize(
    ("argument", "path"),
    [
        ("`/api/devices/${id}/threshold`", "/api/devices/{id}/threshold"),
        ("`/api/devices/${device.id}/rows/${encodeURIComponent(rowId)}`", "/api/devices/{id}/rows/{rowId}"),
        ("`/api/devices/${id}?since=${start}`", "/api/devices/{id}"),
        ("`/api/devices?since=${start}`", "/api/devices"),
        ("'/api/devices?' + params", "/api/devices"),
        ("'/api/devices/' + id + '/rows'", "/api/devices/{id}/rows"),
        ("`/api/devices/${apiToken}`", "?"),
        ("`/api/devices/${load(id, 2)}`", "?"),
        ("`/api/devices-${id}`", "?"),
        ("`/api/devices${suffix}`", "?"),
        ("`${host}/api/devices`", "?"),
        ("`//${host}/devices`", "?"),
        ("base + '/devices'", "?"),
    ],
)
def test_request_paths_keep_the_names_of_their_parts(tmp_path: Path, argument: str, path: str) -> None:
    body = f"return <button onClick={{() => fetch({argument})}}>Go</button>"
    found = [o.text for o in obligations(tmp_path, page(body)) if o.kind == "request"]
    assert found == [f"Page requests {path} GET"]


def test_templated_request_reaches_the_matching_api_action(tmp_path: Path) -> None:
    call = "fetch(`/api/devices/${device.id}/limit`, { method: 'PUT' })"
    source = """[ApiController] [Route("api/devices")]
public class DevicesController : ControllerBase {
  [HttpPut("{deviceId}/limit")] public IActionResult Save(string deviceId) { return Ok(); }
}"""
    files = page(f"return <button onClick={{() => {call}}}>Save</button>")
    unlinked = "Page Unlinked request PUT /api/devices/{id}/limit"
    assert unlinked in [o.text for o in obligations(tmp_path / "a", files)]
    linked = [o.text for o in obligations(tmp_path / "b", files | {"api/Devices.cs": source})]
    assert "Page requests /api/devices/{id}/limit PUT" in linked and unlinked not in linked


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("<input name='order' required={plan === 3}/>", "order required if plan === 3"),
        ("<input name='order' required={!guest && ready}/>", "order required if !guest && ready"),
        ("<input name='order' required={true}/>", "order required"),
        ("<input name='order' required/>", "order required"),
        ("<input {...register('order', { required: !guest })}/>", "order required if !guest"),
        ("<input {...register('order', { required: 'Enter it' })}/>", "order required"),
        ("<input {...register('order', { required: { value: !guest } })}/>", "order required if !guest"),
        ("<input name='order' required={name === 'alice'}/>", "order required if name === ?"),
    ],
)
def test_required_field_keeps_its_condition(tmp_path: Path, body: str, expected: str) -> None:
    assert texts(obligations(tmp_path, page(f"return <form>{body}</form>"))) == {expected}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "<button>{editing ? 'Update plan' : 'Start plan'}</button>",
            "button label if editing then (Update plan) else (Start plan)",
        ),
        (
            "<SaveButton>{busy ? 'Saving…' : <b>{name}</b>}</SaveButton>",
            "SaveButton label if busy then (Saving)",
        ),
        (
            "<a href='/x' aria-label={mode === 'edit' ? 'Open all' : `Open`}/>",
            'a label if mode === "edit" then (Open all) else (Open)',
        ),
        (
            "<input id='find' placeholder={wide ? 'Find a van' : 'Find'}/>",
            "input (find) label if wide then (Find a van) else (Find)",
        ),
        (
            "<button>{late ? 'Late' : early ? 'Early' : 'On time'}</button>",
            "button label if late then (Late)",
        ),
        (
            "<button>{owner === 'alice' ? 'Mine' : 'Other'}</button>",
            "button label if owner === ? then (Mine) else (Other)",
        ),
    ],
)
def test_control_label_keeps_the_condition_that_chooses_it(tmp_path: Path, body: str, expected: str) -> None:
    assert texts(obligations(tmp_path, page(f"return <div>{body}</div>")), "condition") == {expected}


@pytest.mark.parametrize(
    "body",
    [
        "<button>{open ? <Up/> : <Down/>}</button>",
        "<button>{open ? 'Token: abc' : 'Secret 1234567'}</button>",
        "<button>{open ? title : name}</button>",
        "<button>{open ? '' : undefined}</button>",
        "<button className={open ? 'wide' : 'thin'}>Go</button>",
    ],
)
def test_choice_without_plain_text_states_no_label(tmp_path: Path, body: str) -> None:
    assert not [
        t
        for t in texts(obligations(tmp_path, page(f"return <div>{body}</div>")), "condition")
        if "label" in t
    ]


def conditions(found: list[Obligation]) -> set[str]:
    return texts(found, "condition") | texts(found, "prerequisite")


@pytest.mark.parametrize(
    ("test", "expected"),
    [
        ("pathname === '/admin/users'", 'checks pathname === "/admin/users"'),
        ("'/' !== location.pathname", 'checks "/" !== location.pathname'),
        ("!user && request.nextUrl.pathname.startsWith('/devices')", None),
        ("req.method !== 'POST'", 'checks req.method !== "POST"'),
        ("pathname === '/reset/4815162342'", "checks pathname === ?"),
        ("pathname === '/api-key/x'", "checks pathname === ?"),
        ("pathname === '//evil.example'", "checks pathname === ?"),
        ("pathname === '/home/../x'", "checks pathname === ?"),
        ("pathname === 'alice'", "checks pathname === ?"),
        ("file.path === '/home/alice'", "checks file.path === ?"),
        ("req.method === 'alice'", "checks req.method === ?"),
        ("name.startsWith('/devices')", "checks name.startsWith(?)"),
    ],
)
def test_route_guards_show_the_route_they_protect(tmp_path: Path, test: str, expected: str | None) -> None:
    found = conditions(obligations(tmp_path, page(f"if ({test}) return null; return <p>Hi</p>")))
    assert (expected or f"checks {test}".replace("'", '"')) in found


def test_shell_states_redirects_and_checks_passed_to_a_call(tmp_path: Path) -> None:
    body = """if (!user) return <Navigate to="/sign-in" replace/>
  if (old) return <Redirect to={next}/>
  function save() { reply(pathname === "/admin" && role === "Admin" && store(limit)) }
  return <button onClick={save}>Save</button>"""
    found = obligations(tmp_path, page(body, before='import { Navigate } from "react-router-dom"'))
    assert "Page renders Navigate /sign-in if !user" in texts(found, "prerequisite")
    assert "Page renders Redirect if !(!user) && old" in texts(found, "prerequisite")
    expected = 'checks pathname === "/admin" && role === "Admin" && store(limit)'
    assert expected in texts(found, "prerequisite")


@pytest.mark.parametrize("conditional", [False, True])
def test_only_routes_inside_the_pathless_shell_need_sign_in(tmp_path: Path, conditional: bool) -> None:
    routes = (
        RECOVERY.files["web/routes.tsx"]
        + """
function Public(){ return <h1>Public</h1> }
const open = <Route path="/public" element={<Public/>}/>
"""
    )
    if conditional:
        child = '<Route path="/devices" element={<DeviceList/>}/>'
        routes = routes.replace(child, "{ok && " + child + "}")
    cfg = workspace(tmp_path, App(RECOVERY.files | {"web/routes.tsx": routes}, ""))
    expected = "Shell renders Navigate /sign-in if !account"
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        found = read_inventory(conn, cfg, ["/devices", "/devices/:id", "/public"])
    protected = {
        route
        for item in found.pages
        for entry in item.obligations
        if entry.kind == "prerequisite" and entry.text == expected
        for route in (item.route, *entry.also)
    }
    assert protected == {"/devices", "/devices/:id"}
    for route in ("/devices", "/devices/:id", "/public"):
        packet = command(tmp_path, "context", route, "--no-sync")
        assert (expected in packet) == (route in protected)


@pytest.mark.parametrize(
    "parent",
    ["element={flag ? <Shell/> : <Outlet/>}", "element={<Shell/>} {...props}", "element={<Missing/>}"],
)
def test_unresolved_pathless_parent_leaves_a_gap_instead_of_a_guard(tmp_path: Path, parent: str) -> None:
    routes = RECOVERY.files["web/routes.tsx"].replace("element={<Shell/>}", parent)
    cfg = workspace(tmp_path, App(RECOVERY.files | {"web/routes.tsx": routes}, ""))
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        found = read_inventory(conn, cfg, ["/devices"])
    assert any("route parent" in gap for gap in found.gaps)
    assert not any("!account" in entry.text for item in found.pages for entry in item.obligations)
    packet = command(tmp_path, "context", "/devices", "--no-sync")
    assert "route parent" in packet and "!account" not in packet


@pytest.mark.parametrize("block", ["", "if (flag) {"])
def test_pathless_parent_rebinds_when_a_route_stops_shadowing_the_import(tmp_path: Path, block: str) -> None:
    routes = RECOVERY.files["web/routes.tsx"].replace("element={<Shell/>}", "Component={Shell}")
    shadowed = routes.replace(
        "export const routes =", "export function Routes({ Shell }) { " + block + " return"
    )
    shadowed += "}}" if block else "}"
    workspace(tmp_path, App(RECOVERY.files | {"web/routes.tsx": shadowed}, ""))
    first = command(tmp_path, "context", "/devices")
    assert "route parent" in first and "!account" not in first
    (tmp_path / "web/routes.tsx").write_text(routes)
    second = command(tmp_path, "context", "/devices")
    assert "!account" in second and "route parent" not in second
    (tmp_path / "web/Shell.tsx").write_text("export function Other() { return <Outlet/> }")
    third = command(tmp_path, "context", "/devices")
    assert "route parent" in third and "!account" not in third
