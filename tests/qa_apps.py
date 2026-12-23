"""Five compact fictional applications, each built around one planning problem."""

from pathlib import Path
from typing import NamedTuple

from dokimos.core.config import WorkspaceConfig, load_config


class App(NamedTuple):
    files: dict[str, str]
    ticket: str
    # Files replaced after the first map, for a ticket about the edited code.
    edit: dict[str, str] | None = None
    settings: str = ""


ROLES = App(
    {
        "web/routes.tsx": """import { Billing } from "./Billing"
import { Ledger } from "./Ledger"
import { Help } from "./Help"
export const routes = <>
  <Route path="/billing" element={<Billing/>}/>
  <Route path="/ledger" element={<Ledger/>}/>
  <Route path="/help" element={<Help/>}/>
</>
""",
        "web/roles.ts": """export type Role = "Admin" | "Auditor" | "Viewer"
""",
        "web/Billing.tsx": """import { ExportButton } from "./ExportButton"
import type { Role } from "./roles"
export function Billing({ role }: { role: Role }) {
  const refunds = useFeatureFlag("refunds")
  return <section>
    <h1>Billing</h1>
    {role === "Admin" && refunds && <button onClick={startRefund}>Refund invoice</button>}
    {role === "Viewer" && <p>Read-only access</p>}
    <button disabled={!allows("invoice.void")} onClick={startVoid}>Void invoice</button>
    <ExportButton role={role}/>
  </section>
}
""",
        "web/Ledger.tsx": """import { ExportButton } from "./ExportButton"
import type { Role } from "./roles"
export function Ledger({ role }: { role: Role }) {
  return <section><h1>Ledger</h1><ExportButton role={role}/></section>
}
""",
        "web/ExportButton.tsx": """import type { Role } from "./roles"
export function ExportButton({ role }: { role: Role }) {
  const bulk = useFeatureFlag("bulk-export")
  if (role === "Viewer") return null
  return <button disabled={!bulk} onClick={download}>Export ledger</button>
}
""",
        "web/Help.tsx": """export function Help() { return <h1>Help</h1> }
""",
        "specs/billing.spec.ts": """test("an admin refunds an invoice", async ({ page }) => {
  await page.goto("/billing")
  await page.getByRole("button", { name: "Refund invoice" }).click()
})
test("an auditor exports the ledger", async ({ page }) => {
  await page.goto("/ledger")
  await page.getByRole("button", { name: "Export ledger" }).click()
})
""",
    },
    """Control refunds and ledger exports by role and feature flag

Acceptance Criteria:
1. Only an Admin sees "Refund invoice" on Billing, and only while the refunds flag is on.
2. Admin and Auditor can use "Export ledger" on Billing and Ledger while bulk export is on.
3. A Viewer sees neither action and reads "Read-only access" on Billing.
""",
    settings='[map]\npermission_helpers=["allows"]\n',
)

FORMS = App(
    {
        "web/routes.tsx": """import { Subscribe } from "./Subscribe"
import { Welcome } from "./Welcome"
export const routes = <>
  <Route path="/subscribe" element={<Subscribe/>}/>
  <Route path="/welcome" element={<Welcome/>}/>
</>
""",
        "web/plans.ts": """export enum Plan { Starter = "STARTER", Team = "TEAM", Business = "BUSINESS" }
export type Region = "EU" | "US" | "APAC"
export function parseDiscount(value: string) {
  const percent = Number(value)
  return /^\\d+$/.test(value) && percent >= 0 && percent <= 40 ? percent : null
}
""",
        "web/Subscribe.tsx": """import { Plan, parseDiscount, type Region } from "./plans"
const schema = z.object({
  code: z.string().regex(/^[A-Z]{3}-[0-9]{4}$/),
  seats: z.number().min(5).max(250),
  region: z.enum(["EU", "US", "APAC"]),
  startsOn: z.date().min(new Date("2026-01-01")).max(new Date("2026-12-31")),
})
export function Subscribe({ plan, editing, region }: { plan: Plan, editing: boolean, region: Region }) {
  const form = useForm({ resolver: zodResolver(schema) })
  function apply(value: string) {
    if (parseDiscount(value) === null) return setError("Enter a discount from 0 to 40.")
    setDiscount(value)
  }
  return <form onSubmit={form.handleSubmit(values => subscribe(values))}>
    <h1>Subscribe</h1>
    <input name="discount" onChange={event => apply(event.target.value)}/>
    <input name="purchaseOrder" required={plan === Plan.Business}/>
    <button>{editing ? "Update subscription" : "Start subscription"}</button>
  </form>
}
async function subscribe(values) { await fetch("/api/subscriptions", { method: "POST" }) }
""",
        "web/Welcome.tsx": """export function Welcome() { return <h1>Welcome</h1> }
""",
        "api/Subscriptions.cs": """public enum BillingCycle { Monthly, Quarterly, Annual }
public class SubscriptionRequest {
  [Range(1, 36)] public int Months { get; set; }
  public int Seats { get; set; }
  public string Code { get; set; }
  public DateOnly StartsOn { get; set; }
  public BillingCycle Cycle { get; set; }
}
public class SubscriptionValidator : AbstractValidator<SubscriptionRequest> {
  public SubscriptionValidator() {
    RuleFor(x => x.Seats).InclusiveBetween(5, 250);
    RuleFor(x => x.Code).Matches("^[A-Z]{3}-[0-9]{4}$");
    RuleFor(x => x.Cycle).IsInEnum();
  }
}
[Route("api/subscriptions")]
public class SubscriptionsController : ControllerBase {
  [HttpPost]
  public IActionResult Create(SubscriptionRequest request) {
    if (request.StartsOn < new DateOnly(2026, 1, 1)) throw new ArgumentException("Start date too early");
    if (request.Months < 1 || request.Months > 36) return BadRequest();
    return Ok();
  }
}
""",
        "specs/subscribe.spec.ts": """test("rejects a badly formed plan code", async ({ page }) => {
  await page.goto("/subscribe")
  await page.getByRole("button", { name: "Start subscription" }).click()
})
""",
    },
    """Validate new subscriptions on the Subscribe page

Page: /subscribe.

Acceptance Criteria:
1. A plan code has three capital letters, a dash and four digits.
2. A subscription has 5 to 250 seats and lasts 1 to 36 months.
3. The start date falls in 2026. The region is EU, US or APAC.
4. A discount is a whole number from 0 to 40.
5. The Business plan needs a purchase order.
""",
)

RECOVERY = App(
    {
        "web/routes.tsx": """import { DevicePanel } from "./DevicePanel"
import { DeviceList } from "./DeviceList"
import { Shell } from "./Shell"
export const routes = <Route element={<Shell/>}>
  <Route path="/devices" element={<DeviceList/>}/>
  <Route path="/devices/:id" element={<DevicePanel/>}/>
</Route>
""",
        "web/Shell.tsx": """export function Shell({ account }) {
  if (!account) return <Navigate to="/sign-in" replace/>
  return <Outlet/>
}
""",
        "web/middleware.ts": """export function middleware(request) {
  const session = request.cookies.get("visit")
  if (!session && request.nextUrl.pathname.startsWith("/devices")) {
    return NextResponse.redirect(new URL("/sign-in", request.url))
  }
}
""",
        "web/DeviceList.tsx": """export function DeviceList() { return <h1>Devices</h1> }
""",
        "web/DevicePanel.tsx": """export function DevicePanel({ id }: { id: string }) {
  const [error, setError] = useState("")
  const [limit, setLimit] = useState(5)
  async function load() {
    const response = await fetch(`/api/devices/${id}/threshold`)
    if (!response.ok) return setError("Could not load the limit.")
    setLimit(await response.json())
  }
  async function save() {
    try {
      const response = await axios.put(`/api/devices/${id}/threshold`, { limit })
      if (response.status === 409) return setError("The limit changed elsewhere. Reload to continue.")
      setError("")
    } catch {
      setError("Could not save the limit. Try again.")
    }
  }
  return <section>
    <h1>Device limit</h1>
    {error && <p role="alert">{error}</p>}
    {error && <button onClick={load}>Reload limit</button>}
    <button onClick={save}>Save limit</button>
  </section>
}
""",
        "api/Devices.cs": """[Route("api/devices")]
public class DevicesController : ControllerBase {
  [HttpGet("{id}/threshold")]
  public IActionResult Read(string id) { return Ok(5); }
  [HttpPut("{id}/threshold")]
  public IActionResult Save(string id, [FromBody] LimitRequest request) {
    if (request.Limit < 1) throw new ArgumentException("Limit too low");
    return Ok();
  }
}
public class LimitRequest { public int Limit { get; set; } }
""",
        "specs/device.spec.ts": """test("a failed save keeps the edited limit", async ({ page }) => {
  await page.goto("/devices/7")
  await page.getByRole("button", { name: "Save limit" }).click()
})
""",
    },
    """Recover from a failed device limit save

Pages: /devices and /devices/:id.

Acceptance Criteria:
1. When the Device limit cannot be saved, show "Could not save the limit. Try again."
2. When another person changed it first, ask the user to reload.
3. "Reload limit" reads the current value and clears the message.
4. A signed-out visitor goes to sign-in.
""",
)

CONFLICT = App(
    {
        "web/routes.tsx": """import { CancelBooking } from "./CancelBooking"
import { Bookings } from "./Bookings"
export const routes = <>
  <Route path="/bookings" element={<Bookings/>}/>
  <Route path="/bookings/cancel" element={<CancelBooking/>}/>
</>
""",
        "web/Bookings.tsx": """export function Bookings() { return <h1>Bookings</h1> }
""",
        "web/CancelBooking.tsx": """export function CancelBooking({ hoursLeft, reason }) {
  return <form>
    <h1>Cancel booking</h1>
    {hoursLeft < 24 && <p role="alert">Too late to cancel online.</p>}
    <textarea name="reason" maxLength={120} required/>
    <button disabled={hoursLeft < 24}>Confirm cancellation</button>
  </form>
}
""",
        "specs/cancel.spec.ts": """test("a traveller cancels a booking", async ({ page }) => {
  await page.goto("/bookings/cancel")
  await page.getByRole("button", { name: "Confirm cancellation" }).click()
})
""",
    },
    """Cancel booking online

Page: /bookings/cancel.

Acceptance Criteria:
1. A traveller can cancel up to 48 hours before departure.
2. The cancellation reason accepts up to 200 characters.
3. A reason is required.
""",
)

CHECKOUT = """export function Checkout({ total }) {
  const schema = z.object({ coupon: z.number().min(1).max(30) })
  const form = useForm({ resolver: zodResolver(schema) })
  if (total === 0) return <p role="status">Your basket is empty.</p>
  return <form>
    <h1>Checkout</h1>
    {total > 100 && <p>Free delivery</p>}
    <button disabled={total > 5000}>Place order</button>
  </form>
}
"""

DEFECT = App(
    {
        "web/routes.tsx": """import { Checkout } from "./Checkout"
import { Basket } from "./Basket"
export const routes = <>
  <Route path="/basket" element={<Basket/>}/>
  <Route path="/checkout" element={<Checkout/>}/>
</>
""",
        "web/Basket.tsx": """export function Basket() { return <h1>Basket</h1> }
""",
        "web/Checkout.tsx": CHECKOUT,
        "specs/checkout.spec.ts": """test("a customer places an order", async ({ page }) => {
  await page.goto("/checkout")
  await page.getByRole("button", { name: "Place order" }).click()
})
""",
    },
    """Free delivery at Checkout

Acceptance Criteria:
1. An order of 100 or more gets "Free delivery".
2. A coupon takes 1 to 30 percent off.
3. An order over 5000 cannot be placed online.
""",
)

# The seeded defect stays. One rule changes, and the comment moves every other rule down three lines.
EDITED = DEFECT._replace(
    ticket="""Raise the coupon limit at Checkout

Acceptance Criteria:
1. A coupon takes 1 to 50 percent off.
2. Everything else at Checkout stays the same.
""",
    edit={"web/Checkout.tsx": "// Coupons\n// changed\n// today\n" + CHECKOUT.replace("max(30)", "max(50)")},
)

APPS = {
    "roles": ROLES,
    "forms": FORMS,
    "recovery": RECOVERY,
    "conflict": CONFLICT,
    "defect": DEFECT,
    "defect-edited": EDITED,
}


def write(root: Path, files: dict[str, str]) -> None:
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)


def workspace(root: Path, app: App) -> WorkspaceConfig:
    write(root, app.files)
    roles = (("web", "frontend"), ("api", "backend"), ("specs", "tests"))
    repos = "".join(
        f'[[repos]]\nid="{name}"\nroot="{root / name}"\nrole="{role}"\n'
        for name, role in roles
        if (root / name).is_dir()
    )
    private = root / ".dokimos"
    private.mkdir(mode=0o700)
    config = private / "config.toml"
    config.write_text('[app]\nbase_url="https://app.example.test"\n' + app.settings + repos)
    config.chmod(0o600)
    return load_config(config)
