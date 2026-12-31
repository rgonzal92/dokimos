import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import * as v from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { Browser, control } from "../src/browser/hosts/index.ts";
import { workspaceConfig } from "../src/core/config.ts";
import { act, snapshot } from "../src/core/models.ts";
import { render } from "../src/core/report/index.ts";
import { evaluateRun, finishRun, readRun, record, startRun } from "../src/store/report.ts";
import { discoveryCommand } from "./discovery-command.ts";
import { type Input, idOf, recordedRun } from "./run-client.ts";

const settings = `[start_check]
path="/home"
account=["[data-testid=\\"account\\"]","Sandbox"]
role=["#role","Viewer"]
[start_check.context_markers]
agency=[".agency","North"]
`;
const bar = (role = "Viewer", agency = "North") =>
  `<link rel=icon href="data:,"><b data-testid=account>Sandbox</b><b id=role>${role}</b><b class=agency>${agency}</b>`;
const goto: Input["steps"] = [{ op: "goto", target: "/items" }];
function site(top: string, home = "") {
  return recordedRun(
    (req, res) => {
      if (home && req.url === "/home") return void res.writeHead(302, { location: home }).end();
      res.writeHead(200, { "content-type": "text/html" }).end(`${top}<h1>Items</h1>`);
    },
    { pages: ["/items"], settings },
  );
}
test("a matching start is verified once inside the first call and recorded without the account label", async () => {
  const { send, reset, batch, decision, hits, kinds, db, client } = await site(bar());
  const first = await reset();
  expect(client.info()).toContain("start_check=on");
  const wrong = await send(first, goto, batch(4));
  expect(wrong.error).toContain("Nothing was sent or saved");
  expect(hits).toEqual([]);
  const opened = await send(first, goto, [decision(), batch()]);
  expect(opened).toMatchObject({ ok: true, matched_route: "/items" });
  expect(hits).toEqual(["/home", "/items"]);
  expect(kinds()).toEqual(["start", "session", "decision", "batch", "began", "observation"]);
  const session = readRun(db, "trial")[1];
  expect(session).toMatchObject({
    route: "/home",
    matched: ["account", "role", "agency"],
    missing: [],
    labels: { role: "Viewer", agency: "North" },
  });
  expect(JSON.stringify(session)).not.toContain("Sandbox");
  await send(idOf(opened.snapshot), goto, batch());
  expect(hits).toEqual(["/home", "/items", "/items"]);
}, 30000);
type Header = { account?: string; role?: string; agency?: string };
async function switching(shown: Header, more = "") {
  const run = await recordedRun(
    (req, res) => {
      const [, act, name = ""] = req.url?.split("/") ?? [];
      if (act === "choose") shown.agency = name;
      if (act === "choose" || act === "delete") return void res.writeHead(302, { location: "/home" }).end();
      const { account = "Sandbox", role = "Viewer", agency = "North" } = shown;
      const page = `<link rel=icon href="data:,"><h1>Items</h1><button onclick="location='/delete'">Delete</button>`;
      const header = `<b data-testid=account>${account}</b><b id=role>${role}</b><b class=agency>${agency}</b>
        <button onclick="location='/choose/North'">North</button>`;
      res.writeHead(200, { "content-type": "text/html" }).end(page + (req.url === "/items" ? "" : header));
    },
    { pages: ["/items"], settings: more + settings },
  );
  const read = { rule: "Prerequisite", verified: false };
  return { ...run, look: (attempt = 1) => [run.decision(attempt, read), run.batch(attempt)] };
}
const present: Input["steps"] = [{ op: "check", target: "role:button:Delete", value: "visible" }];
test("a wrong Agency keeps stopping test steps, however the call is repeated", async () => {
  const { client, send, reset, batch, decision, hits, kinds, db, look, workspace } = await switching({
    agency: "South",
  });
  const first = await reset();
  const plan = [decision(), batch()];
  const stopped = await send(first, goto, plan);
  expect(stopped).toMatchObject({ ok: false, start_check: "differs: agency", steps_completed: 0 });
  expect(stopped.error).toContain("No test step ran and the plan was not saved");
  expect(stopped.snapshot).toContain("South");
  for (const steps of [
    goto,
    present,
    [{ op: "click", target: "role:button:Delete" }],
  ] satisfies Input["steps"][])
    expect((await send(first, steps, plan)).start_check, JSON.stringify(steps)).toBe("differs: agency");
  expect(hits).toEqual(["/home", "/home"]);
  expect(new Set(kinds().slice(1))).toEqual(new Set(["session"]));
  expect(readRun(db, "trial")[1]).toMatchObject({ matched: ["account", "role"], missing: ["agency"] });
  const looked = await send(first, goto, look());
  expect(looked).toMatchObject({ ok: true, start_check: "differs: agency", matched_route: "/items" });
  expect(hits.slice(2)).toEqual(["/home", "/items"]);
  const entries = kinds().length;
  const read = await send(idOf(looked.snapshot), present, batch());
  expect(read.ok, read.error ?? "").toBe(true);
  expect(read.start_check).toBeUndefined();
  expect(kinds().slice(entries)).toEqual(["batch", "began", "observation"]);
  finishRun(db, "trial");
  const home = await client.execute(v.parse(act, { steps: [{ op: "goto", target: "/home" }] }));
  const id = idOf(home.result?.snapshot);
  const north = { op: "click", target: "role:button:North" } as const;
  const chosen = await client.execute(v.parse(act, { snapshot_id: id, steps: [north] }));
  expect(chosen.result?.ok, chosen.result?.error ?? "").toBe(true);
  const [opening] = readRun(db, "trial");
  startRun(db, "next", { ...opening, started_ms: undefined }, workspace);
  const tested = await send(idOf(chosen.result?.snapshot), [...goto, ...present], plan, { run_id: "next" });
  expect(tested, tested.error ?? "").toMatchObject({ ok: true, start_check: "matches" });
  expect(readRun(db, "next").map((e) => e.kind)[1]).toBe("session");
}, 40000);
test("read-only setup notices when the user corrects the page, and only then test steps run", async () => {
  const shown: Header = { account: "Other", agency: "South" };
  const { send, reset, batch, decision, hits, look } = await switching(shown);
  const stopped = await send(await reset(), goto, [decision(), batch()]);
  expect(stopped.start_check).toBe("differs: account, agency");
  expect(hits).toEqual(["/home"]);
  Object.assign(shown, { account: "Sandbox", agency: "North" });
  const looked = await send(idOf(stopped.snapshot), goto, look());
  expect(looked).toMatchObject({ ok: true, start_check: "matches", matched_route: "/items" });
  const tested = await send(idOf(looked.snapshot), present, [decision(2), batch(2)]);
  expect(tested.ok, tested.error ?? "").toBe(true);
  expect(tested.start_check).toBeUndefined();
}, 40000);
test("turning a failed Start Check off does not let the same run continue", async () => {
  const { send, reset, batch, decision, hits, workspace } = await switching({ role: "Dispatcher" });
  const stopped = await send(await reset(), goto, [decision(), batch()]);
  expect(stopped.start_check).toBe("differs: role");
  const file = join(workspace, ".dokimos/config.toml");
  writeFileSync(file, readFileSync(file, "utf8").split("[start_check]")[0] ?? "");
  const refused = await send(await reset(), goto, [decision(), batch()]);
  expect(refused.error).toMatch(/turned off after it failed.*Nothing was sent or saved/);
  expect(hits).toEqual(["/home"]);
}, 40000);
test("a reconnected client of a Shared Browser compares again", async () => {
  const shown: Header = {};
  const { client, send, reset, batch, decision, workspace } = await switching(
    shown,
    "shared=true\nheadless=false\n",
  );
  const next = new Browser(workspace);
  onTestFinished(async () => {
    await next.close();
    await control("release", workspace);
  });
  const opened = await send(await reset(), goto, [decision(), batch()]);
  expect(opened, opened.error ?? "").toMatchObject({ ok: true, start_check: "matches" });
  await client.close();
  shown.role = "Administrator";
  const id = idOf((await next.execute(v.parse(snapshot, {}))).text);
  const plan = [decision(2), batch(2)];
  const again = await next.execute(v.parse(act, { run_id: "trial", plan, snapshot_id: id, steps: goto }));
  expect(again.result?.start_check, again.error).toBe("differs: role");
}, 60000);
test("errors on the start page reach the reply and stay open in the report", async () => {
  const { send, reset, batch, decision, db, workspace } = await recordedRun(
    (req, res) => {
      const failing = `<script>console.error("start failed");fetch("/broken")</script>`;
      const text = req.url === "/home" ? bar() + failing : bar();
      res.writeHead(req.url === "/broken" ? 500 : 200, { "content-type": "text/html" }).end(text);
    },
    { pages: ["/items"], settings },
  );
  const opened = await send(await reset(), goto, [decision(), batch()]);
  expect(opened).toMatchObject({ ok: true, evidence: { console: 0, http: 0 } });
  expect(opened.start_check).toMatch(/^matches\. Start page activity: .*console.*http/);
  const text = () => render("trial", evaluateRun(db, "trial", workspace)).text;
  expect(text()).toContain('"activity":["console","http"]');
  expect(text()).toContain('"Unresolved activity":["console in start-check.2","http in start-check.2"]');
  const review = (key: string, source: string) =>
    record(
      db,
      "trial",
      {
        kind: "review",
        resolved: [`${key} in start-check.2`],
        source,
        reference: "Known",
        evidence: "Known notice",
      },
      { workspace },
    );
  expect(() => review("http", "user")).toThrow(/Only the user can accept/);
  expect(() => review("console", "rule")).toThrow(/Only the user can accept/);
  review("console", "user");
  expect(text()).toContain('"Unresolved activity":["http in start-check.2"]');
}, 30000);
test("a batch recorded without plan waits for the Start Check", async () => {
  const { client, reset, batch, decision, hits, db, workspace } = await site(bar());
  await reset();
  const { batch: id } = record(db, "trial", [decision(), batch()], { workspace });
  const { result } = await client.execute(v.parse(act, { run_id: id, steps: goto }));
  expect(result?.error).toContain("Send a new Attempt as plan");
  expect(hits).toEqual([]);
}, 30000);
test("start names only a configured role or Agency, and never the account", async () => {
  const { db, workspace } = await site(bar());
  const [opening] = readRun(db, "trial");
  let attempt = 0;
  const start = (start_check: Record<string, unknown>) =>
    startRun(db, `other-${++attempt}`, { ...opening, start_check }, workspace);
  expect(() => start({ account: "Jane Doe" })).toThrow(/Invalid report fields/);
  expect(() => start({ role: "Gérant" })).not.toThrow();
  expect(() => start({ role: "Viewer 1234567" })).not.toThrow();
  writeFileSync(
    join(workspace, ".dokimos/config.toml"),
    '[app]\nbase_url="http://127.0.0.1:1"\n[start_check]\nrole=["#role","Viewer"]\n',
  );
  expect(() => start({ context_markers: { agency: "North" } })).toThrow(/Configure each context marker/);
});
test("a run can name another role, and labels may appear late", async () => {
  const late = `<div id=top></div><script>setTimeout(()=>{top.document.getElementById("top").innerHTML=\`${bar("Dispatcher")}\`},1200)</script>`;
  const { send, reset, batch, decision, db } = await recordedRun(
    (_, res) => void res.writeHead(200, { "content-type": "text/html" }).end(late),
    { pages: ["/items"], settings, start: { start_check: { role: "Dispatcher" } } },
  );
  const opened = await send(await reset(), goto, [decision(), batch()]);
  expect(opened.ok, opened.error ?? "").toBe(true);
  expect(readRun(db, "trial")[1]).toMatchObject({ missing: [], labels: { role: "Dispatcher" } });
}, 30000);
test("a lost sign-in at the start is recorded and never opens the tested page", async () => {
  const { send, reset, batch, decision, hits, kinds, db } = await site("<input>", "/login");
  const stopped = await send(await reset(), goto, [decision(), batch()]);
  expect(stopped).toMatchObject({ ok: false, auth_expired: true });
  expect(stopped.snapshot).toBeUndefined();
  expect(hits).not.toContain("/items");
  expect(kinds()).toEqual(["start", "session"]);
  expect(readRun(db, "trial")[1]).toMatchObject({
    matched: [],
    missing: [],
    auth_expired: true,
    stop_screenshot: expect.stringContaining("stop-"),
  });
}, 30000);

test("a 401 on the start page leaves nothing open once a later check matches", async () => {
  let status = 401;
  const { client, send, reset, batch, decision, db, workspace } = await recordedRun(
    (_, res) => void res.writeHead(status, { "content-type": "text/html" }).end(bar()),
    { pages: ["/items"], settings },
  );
  const stopped = await send(await reset(), goto, [decision(), batch()]);
  expect(stopped).toMatchObject({ ok: false, auth_expired: true });
  status = 200;
  const id = idOf((await client.execute({ reload_auth: true })).text);
  const opened = await send(id, goto, [decision(), batch()]);
  expect(opened, opened.error ?? "").toMatchObject({ ok: true, start_check: "matches" });
  const text = render("trial", evaluateRun(db, "trial", workspace)).text;
  expect(text).toContain('"Unresolved activity":[]');
  expect(text).toContain("http in start-check.2");
}, 30000);
test("a held case resumes only at its exact address, however the page is reached", async () => {
  const { send, reset, batch, decision, hits, db, workspace } = await recordedRun(
    (_, res) =>
      void res
        .writeHead(200, { "content-type": "text/html" })
        .end('<link rel=icon href="data:,"><h1>Orders</h1><button>Delete</button>'),
    { pages: ["/orders", "/admin/list"] },
  );
  const opened = await send(
    await reset(),
    [{ op: "goto", target: "/admin/list" }],
    [decision(1, { rule: "Prerequisite", verified: false }), batch()],
  );
  const at = "/orders?status=In Progress&name=O'Brien";
  record(db, "trial", decision(2, { authorized: false, resume: { path: at } }), { workspace });
  const plan = [decision(3), batch(3)];
  for (const target of [at.slice(1), "/orders", "/orders?status=Open&name=O'Brien"]) {
    const refused = await send(idOf(opened.snapshot), [{ op: "goto", target }], plan);
    expect(refused.error, target).toContain("Resume this held case with goto");
  }
  expect(hits).toEqual(["/admin/list"]);
  const back = await send(idOf(opened.snapshot), [{ op: "goto", target: at }], plan);
  expect(back.ok, back.error ?? "").toBe(true);
  expect(hits.at(-1)).toBe("/orders?status=In%20Progress&name=O%27Brien");
}, 30000);

const secret = "123456789";
const orders = () =>
  recordedRun(
    (req, res) =>
      void res
        .writeHead(200, { "content-type": "text/html" })
        .end(
          `<link rel=icon href="data:,"><h1>Orders</h1><a href="/orders/${secret}">Open first</a><button>Delete</button><p>${req.url === "/orders" ? "List" : "Detail"}</p>`,
        ),
    { pages: ["/orders", "/orders/:id"] },
  );
const remove: Input["steps"][number] = { op: "click", target: "role:button:Delete" };
test.each<[string, Record<string, unknown>, Input["steps"], string[], string]>([
  [
    "a safe record",
    { path: "/orders/17" },
    [{ op: "goto", target: "/orders/17" }],
    ["/orders", "/orders/18"],
    "/orders/17",
  ],
  [
    "a private record through its list",
    { path: "/orders", steps: [{ op: "click", target: "role:link:Open first" }] },
    [
      { op: "goto", target: "/orders" },
      { op: "click", target: "role:link:Open first" },
    ],
    ["/orders/17"],
    `/orders/${secret}`,
  ],
  [
    "a private record the user names again",
    { path: "/orders/:id", needs_record: true },
    [{ op: "goto", target: `/orders/${secret}` }],
    ["/orders/:id", "/orders/{id}", "/orders"],
    `/orders/${secret}`,
  ],
])(
  "a held case resumes %s at a real address and keeps private IDs out of the journal",
  async (_, resume, steps, wrong, reached) => {
    const { send, reset, batch, decision, hits, db, workspace } = await orders();
    const held = decision(1, { authorized: false, resume });
    record(db, "trial", held, { workspace });
    const id = await reset();
    const plan = [decision(2), batch(2)];
    for (const first of [remove, ...wrong.map((target) => ({ op: "goto", target }) as const)]) {
      const refused = await send(id, [first], plan);
      expect(refused.error, JSON.stringify(first)).toMatch(
        /Resume this held case with goto .*Nothing was sent or saved/,
      );
    }
    expect(hits).toEqual([]);
    const back = await send(id, steps, plan);
    expect(back.ok, back.error ?? "").toBe(true);
    expect(hits.at(-1)).toBe(reached);
    expect((await send(idOf(back.snapshot), [remove], batch(2))).ok).toBe(true);
    expect(hits.join()).not.toMatch(/:id|%7B|\{/);
    expect(JSON.stringify(readRun(db, "trial"))).not.toContain(secret);
  },
  30000,
);
test("a held case accepts application addresses without indexed routes and requires lasting targets", async () => {
  const { decision, db, workspace } = await orders();
  const hold = (resume: Record<string, unknown>, more = {}) =>
    record(db, "trial", decision(1, { authorized: false, resume, ...more }), { workspace });
  for (const [resume, reason] of [
    [{ path: "orders" }, /Start resume.path/],
    [{ path: "//evil.test/orders" }, /Start resume.path/],
    [{ path: "blob:http://app.test/1" }, /Start resume.path/],
    [{ path: "/orders/:id" }, /Nobody can open a pattern/],
    [{ path: "/orders/17", needs_record: true }, /needs_record only with a pattern/],
    [{ path: "/orders?assignee=jane.doe@example.test" }, /private record ID or email/],
    [{ path: "/orders?assignee=jane.doe%40example.test" }, /private record ID or email/],
    [{ path: "/login" }, /application address/],
    [{ path: "/orders?api-key=private" }, /private record ID or email/],
    ...["e24", "f1", "f1e2", "s12:e24", "s12"].map(
      (target) => [{ path: "/orders", steps: [{ op: "click", target }] }, /lasting targets/] as const,
    ),
    [
      { path: "/orders", steps: [{ op: "fill", target: "role:textbox:Note", value: "token=abc" }] },
      /lasting targets/,
    ],
  ] as const)
    expect(() => hold(resume), JSON.stringify(resume)).toThrow(reason);
  expect(() => hold({ path: "/orders" }, { authorized: true })).toThrow(/only on a held decision/);
  hold({
    path: "/orders/3f2b8c1e-abcd-4fab-8cde-fabcdeabcdef",
    steps: [{ op: "click", target: "open_first" }],
  });
  const long = {
    path: "/orders?view=equipment-inspection-history-2024&next=level2support&step=q4report2024&tab=Report2024&view=orderHistoryDetails&from=integrations-overview",
  };
  record(db, "trial", decision(2, { authorized: false, resume: long }), { workspace });
  expect(readRun(db, "trial")).toHaveLength(3);
});

test("a recorded check teaches a later request without a source generation and only for its organization", async () => {
  const { workspace, send, reset, batch, decision, client } = await recordedRun(
    (_req, res) => {
      res
        .writeHead(200, { "content-type": "text/html" })
        .end(`${bar()}<h1>Items</h1><b id=limit>Enabled</b><button>Delete</button>`);
    },
    { pages: ["/items"], application: 'revision="abc"', settings },
  );
  const opened = await send(await reset(), goto, [decision(), batch()]);
  expect(opened.ok, opened.error ?? "").toBe(true);
  const live = {
    account: ['[data-testid="account"]', "Sandbox"],
    role: ["#role", "Viewer"],
    context: { agency: [".agency", "North"] },
    route: "/items",
    ready: ["h1", "Items"],
    settings: [["#limit", "Enabled"]],
  };
  const checked = await send(idOf(opened.snapshot), present, [
    decision(2, { live }),
    { ...batch(2), snapshot_id: idOf(opened.snapshot) },
  ]);
  expect(checked.ok, checked.error ?? "").toBe(true);
  await client.close();
  const brief = (name: string) =>
    discoveryCommand(
      workspace,
      ["context", "--request", "Check the items", "--page", "/items", "--seed", name],
      {},
    );
  const same = brief("same");
  expect(same.status, same.stderr).toBe(0);
  expect(same.stdout).toContain("Setting control limit was visible");
  const file = join(workspace, ".dokimos/config.toml");
  writeFileSync(file, readFileSync(file, "utf8").replace("North", "South"));
  const other = brief("other");
  expect(other.status, other.stderr).toBe(0);
  expect(other.stdout).not.toContain("Setting control");
});

test("a recorded nested check teaches only that frame and a later matching check recalls it", async () => {
  const { send, reset, decision, batch, workspace, db } = await recordedRun(
    (req, res) => {
      const content =
        req.url === "/panel"
          ? '<iframe id="options" src="/choices"></iframe>'
          : req.url === "/choices"
            ? "<h1>Choices</h1><b id=limit>Enabled</b><button>Delete</button>"
            : `${bar()}<iframe id="panel" src="/panel"></iframe>`;
      res.writeHead(200, { "content-type": "text/html" }).end(content);
    },
    { pages: ["/items"], application: 'revision="abc"', settings },
  );
  const opened = await send(await reset(), goto, [decision(), batch()]);
  const live = {
    account: ['[data-testid="account"]', "Sandbox"],
    role: ["#role", "Viewer"],
    context: { agency: [".agency", "North"] },
    route: "/items",
    ready: ["h1", "Choices"],
    frame_origin: workspaceConfig(workspace).app.base_url,
  };
  async function check(snapshot: string | undefined, run_id: string) {
    const attempt = 2;
    const id = idOf(snapshot);
    const scope = snapshot?.match(/(f\d+)e\d+ button Delete/)?.[1];
    expect(scope, snapshot).toBeTruthy();
    const result = await send(
      id,
      [{ op: "check", scope, target: "role:button:Delete", value: "visible" }],
      [
        decision(attempt, { live: { ...live, settings: run_id === "trial" ? [["#limit", "Enabled"]] : [] } }),
        { ...batch(attempt), snapshot_id: id, frame: `${id}:${scope}` },
      ],
      { run_id },
    );
    expect(result.ok, result.error ?? "").toBe(true);
    return result;
  }
  await check(opened.snapshot, "trial");
  expect(readRun(db, "trial").at(-1)).toMatchObject({
    frame_key: expect.any(String),
    memory_scope: expect.any(String),
  });
  finishRun(db, "trial");
  const [opening] = readRun(db, "trial");
  startRun(db, "second", { ...opening, started_ms: undefined }, workspace);
  const again = await send(await reset(), goto, [decision(), batch()], { run_id: "second" });
  const next = await check(again.snapshot, "second");
  expect(next.cached_observation).toContain("Setting control limit was visible");
});

test.each([
  ["fill", "PASS"],
  ["select", "PASS"],
  ["select", "FAIL"],
  ["fill", "BLOCKED"],
] as const)(
  "protected %s must change the same field before native readback (%s)",
  async (op, verdict) => {
    const target = "testid:priority";
    const control =
      op === "fill"
        ? "<input type=text data-testid=priority value=Low>"
        : "<select data-testid=priority><option>Low</option><option>High</option></select>";
    const { workspace, send, db, reset, batch, decision } = await recordedRun(
      (_req, res) => {
        res
          .writeHead(200, { "content-type": "text/html" })
          .end(
            bar() +
              "<h1>Items</h1>" +
              control +
              `<script>const field=document.querySelector("[data-testid=priority]");field.value=localStorage.getItem("saved")||"${verdict === "BLOCKED" ? "High" : "Low"}";if(${verdict === "PASS"})field.oninput=()=>localStorage.setItem("saved",field.value)</script>`,
          );
      },
      {
        pages: ["/items"],
        settings,
        start: {
          cases: [
            {
              id: "C1",
              intent: "CHECK BEHAVIOR",
              criteria: ["Shown"],
              pages: ["/items"],
              prerequisites: [],
              protected: true,
              persistence: true,
              persistence_target: target,
              persistence_value: "High",
            },
          ],
        },
      },
    );
    const live = {
      account: ['[data-testid="account"]', "Sandbox"],
      role: ["#role", "Viewer"],
      context: { agency: [".agency", "North"] },
      route: "/items",
      ready: ["h1", "Items"],
    };
    let result = await send(await reset(), goto, [decision(1, { rule: "Prerequisite" }), batch()]);
    expect(result.ok, result.error ?? "").toBe(true);
    for (const step of [
      { op, target, value: "High" },
      { op: "reload" as const },
      { op: "check" as const, target, value: "persisted" },
    ]) {
      const snapshot_id = idOf(result.snapshot);
      const b = { ...batch(2), snapshot_id };
      result = await send(snapshot_id, [step], step.op === op ? [decision(2, { live }), b] : b, {
        screenshot: step.op === "check",
      });
      if (verdict === "BLOCKED") {
        expect(result.ok).toBe(false);
        expect(evaluateRun(db, "trial", workspace).results[0]?.verdict).toBe("BLOCKED");
        expect(readRun(db, "trial").at(-1)).not.toHaveProperty("field");
        return;
      }
      if (verdict === "FAIL" && step.op === "check") expect(result.check_failed).toBe(true);
      else expect(result.ok, result.error ?? "").toBe(true);
    }
    record(
      db,
      "trial",
      {
        kind: "assessment",
        case: "C1",
        attempt: 2,
        actual: verdict === "PASS" ? "Priority survived reload" : "Priority reverted",
        batch: result.batch,
        conclusion: verdict === "PASS" ? "match" : "contradiction",
        decisive: true,
        viewed: true,
      },
      { workspace },
    );
    expect(evaluateRun(db, "trial", workspace).results[0]?.verdict).toBe(verdict);
  },
  30000,
);
