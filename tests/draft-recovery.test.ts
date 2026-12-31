import {
  closeSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  openSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach, expect, test } from "vitest";
import { flock } from "../src/core/linux.ts";
import { seed, update } from "../src/core/plan/index.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { readPlan, savePlan } from "../src/store/plans.ts";
import { readRun } from "../src/store/report.ts";
import { plans } from "../src/surface/plans.ts";
import { discoveryCommand } from "./discovery-command.ts";

let cwd: string;
const file = (name: string) => join(cwd, ".dokimos", name);
const cli = (...args: string[]) =>
  discoveryCommand(cwd, args, { issue: { fields: { summary: "Check /orders" } } });
beforeEach(() => {
  cwd = mkdtempSync(join(tmpdir(), "draft-"));
  mkdirSync(file("plans"), { recursive: true, mode: 0o700 });
  writeFileSync(
    file("config.toml"),
    '[app]\nbase_url="https://app.test"\n[[repos]]\nid="ui"\nrole="frontend"\nroot="."\n[jira]\nproject_key="DEMO"\n',
    { mode: 0o600 },
  );
  return () => rmSync(cwd, { recursive: true, force: true });
});

test.each([
  ["context", "DEMO-7", "--goal=wrong", "--seed", "demo"],
  ["plans", "seed", "DEMO-7", "--goal="],
  ["context", "/orders", "--goal=auto", "--seed", "demo"],
  ["plans", "seed", "--diff", "main", "--goal=REPRODUCE"],
  ["context", "/orders?token=hidden", "--details"],
  ["context", "//example.test/orders", "--details"],
  ["context", "/orders/%2e%2e/users", "--details"],
  ["plans", "seed", "/orders/../users"],
  ["context", "DEMO-7", "--details", "--seed", "demo"],
  ["context", "DEMO-7", "--goal="],
  ["context", "DEMO-7", "--seed="],
  ["context", "DEMO-7", "--seed", "demo", "--goal=wrong", "--goal=auto"],
  ["context", `/${"x".repeat(600)}`, "--seed", "demo"],
])("reject invalid arguments before reads or writes %#", (...args) => {
  expect(cli(...args).status).toBe(1);
  expect(existsSync(join(cwd, "calls"))).toBe(false);
  expect(existsSync(file("map.db"))).toBe(false);
  expect(existsSync(file("ledger.db"))).toBe(false);
});

test("inspection never creates a missing ledger", () => {
  const r = cli("plans", "demo", "--inspect");
  expect(r.status).toBe(1);
  expect(existsSync(file("ledger.db"))).toBe(false);
});
test("inspection refuses an uninitialized ledger without migrating it", () => {
  const path = file("ledger.db");
  writeFileSync(path, "", { mode: 0o600 });
  expect(cli("plans", "demo", "--inspect").stderr).toContain("Could not verify");
  expect(statSync(path).size).toBe(0);
});
test("inspect the exact draft and recover inventory under a persistent Markdown lock", () => {
  const fd = openSync(file("plans"), "r");
  try {
    flock(fd, { nonblocking: true });
    const lost = cli("context", "7", "--goal=REPRODUCE", "--seed", "demo");
    expect(lost.status).toBe(1);
    expect(lost.stderr).toMatch(/already saved.*Markdown.*plans demo --inspect/);
    expect(cli("plans", "demo").stderr).toContain("plans demo --inspect");
    const ledger = file("ledger.db");
    const before = statSync(ledger).mtimeMs;
    const reply = cli("plans", "demo", "--inspect");
    expect(reply.status, reply.stderr).toBe(0);
    expect(JSON.parse(reply.stdout.split("\n")[1] ?? "")).toMatchObject({
      plan_id: "demo",
      target: "7",
      ticket: "DEMO-7",
      pasted: false,
      created_ms: expect.any(Number),
      generation: expect.stringMatching(/^[a-f0-9]{64}$/),
      obligations: 0,
      status: "draft",
    });
    expect(cli("plans", ".dokimos/plans/demo.md", "--inspect").stdout).toBe(reply.stdout);
    expect(statSync(ledger).mtimeMs).toBe(before);
    expect(cli("plans", "demo", "--inventory").stdout).toContain("[]");
    expect(existsSync(file("plans/demo.md"))).toBe(false);
    expect(cli("context", "DEMO-8", "--seed", "demo").stderr).toMatch(/already saved.*plans demo --inspect/);
    expect(readFileSync(join(cwd, "calls"), "utf8")).toBe("acli worker ");
  } finally {
    closeSync(fd);
  }
});

async function inWorkspace(run: () => Promise<void>) {
  const original = process.cwd();
  process.chdir(cwd);
  try {
    await run();
  } finally {
    process.chdir(original);
  }
}
test("a racing seed cannot overwrite the first saved ticket or pick another ID", () =>
  inWorkspace(async () => {
    writeFileSync("ticket.txt", "No clues");
    const attempt = (key: string) =>
      plans("context", [key, "--seed", "demo", "--paste", "@ticket.txt", "--no-sync"]);
    const [a, b] = await Promise.allSettled([attempt("DEMO-1"), attempt("DEMO-2")]);
    expect(a.status).toBe("fulfilled");
    expect(b).toMatchObject({
      status: "rejected",
      reason: expect.objectContaining({
        message: expect.stringMatching(/Duplicate plan ID.*plans demo --inspect/),
      }),
    });
    expect(await plans("plans", [])).toBe("demo");
    expect(await plans("plans", ["demo", "--inspect"])).toContain('"ticket":"DEMO-1"');
  }));
test("storage failure during discovery cannot establish a duplicate or successful write", () =>
  inWorkspace(async () => {
    const attempt = plans("plans", ["seed", "/orders", "--name", "demo", "--no-sync"]);
    mkdirSync(file("ledger.db"));
    await expect(attempt).rejects.toThrow(/Could not confirm.*plans demo --inspect/);
    expect(existsSync(file("plans/demo.md"))).toBe(false);
  }));

test("interrupted seed reply preserves a published copy and an inspectable draft", () =>
  inWorkspace(async () => {
    writeFileSync("ticket.txt", "No clues");
    const result = plans("context", ["DEMO-7", "--seed", "demo", "--no-sync", "--paste", "@ticket.txt"], {
      brief: () => {
        throw new Error("/tmp/private");
      },
    });
    await expect(result).rejects.toThrow(/already saved.*format.*plans demo --inspect/);
    expect(readFileSync(file("plans/demo.md"), "utf8")).toContain("DEMO-7");
    const inspected = await plans("plans", ["demo", "--inspect"]);
    expect(inspected).toContain('"pasted":true');
    expect(await plans("plans", ["demo"])).toContain(inspected);
  }));

test("legacy plans identify missing generations and refuse incomplete or inconsistent identities", () => {
  const db = connectLedger(file("ledger.db"));
  try {
    savePlan(db, seed("legacy", "", {}, { base: "main~1", now: 1, build: "old" }));
    savePlan(db, seed("large", `/${"x".repeat(600)}`, {}, { now: 1, build: "old" }));
    savePlan(db, seed("mismatch", "DEMO-1", {}, { ticket: "DEMO-2", now: 1, build: "old" }));
  } finally {
    db.close();
  }
  const inspect = (id: string) => cli("plans", id, "--inspect");
  const report = inspect("legacy");
  expect(JSON.parse(report.stdout.split("\n")[1] ?? "")).toMatchObject({
    base: "main~1",
    generation: "unavailable",
  });
  expect(inspect("large").status).toBe(1);
  expect(inspect("mismatch").status).toBe(1);
  expect(inspect("absent").stderr).toContain("original attempt ended");
});

function legacy(target: string) {
  const draft = seed("legacy", target, {}, { now: 1, build: "old" });
  const plan = update(draft, {
    obligations: [{ id: "A", text: "Open the form", origin: "ai" }],
    cases: [
      {
        id: "C1",
        obligation_ids: ["A"],
        status: "PLANNED",
        intent: "CHECK BEHAVIOR",
        priority: "P1",
        source: "User",
        steps: "Open",
        expected: "Form appears",
      },
    ],
    final: true,
  });
  const db = connectLedger(file("ledger.db"));
  try {
    savePlan(db, plan);
  } finally {
    db.close();
  }
  return plan;
}
test.each([
  ["save", "legacy", "--record", JSON.stringify({ notes: ["Edited"] })],
  ["start", "legacy", "--run", "trial"],
])("refuse %s before changing a legacy plan with an unverifiable identity", (...args) => {
  const plan = legacy(`/${"x".repeat(600)}`);
  const result = cli("plans", ...args);
  expect(result.status).toBe(1);
  expect(result.stderr).toContain("Cannot safely verify");
  expect(existsSync(file("plans/legacy.md"))).toBe(false);
  const db = connectLedger(file("ledger.db"));
  try {
    expect(readPlan(db, "legacy")).toEqual(plan);
    expect(readRun(db, "trial")).toEqual([]);
  } finally {
    db.close();
  }
});

test("a failed Markdown publication identifies the committed run and its recovery command", () => {
  legacy("/orders");
  const fd = openSync(file("plans"), "r");
  try {
    flock(fd, { nonblocking: true });
    const result = cli("plans", "start", "legacy", "--run", "trial");
    expect(result.status).toBe(1);
    expect(result.stderr).toMatch(/Run trial already started.*report trial.*Do not restart/);
    expect(cli("report", "trial").stdout).toContain("C1");
  } finally {
    closeSync(fd);
  }
});

test("recover the saved rows after a lost successful reply without repeating discovery", () => {
  writeFileSync(
    join(cwd, "Order.tsx"),
    'export function Order(){return <input maxLength={10} />}\nexport const routes = [{path:"/orders",component: Order}]',
  );
  expect(cli("context", "DEMO-1", "--seed", "demo").status).toBe(0);
  const inspected = cli("plans", "demo", "--inspect");
  expect(inspected.stdout).toContain('"ticket":"DEMO-1"');
  const rows = JSON.parse(cli("plans", "demo", "--inventory").stdout.split("\n")[1] ?? "");
  expect(rows.length).toBeGreaterThan(0);
  expect(JSON.parse(inspected.stdout.split("\n")[1] ?? "").obligations).toBe(rows.length);
  expect(readFileSync(join(cwd, "calls"), "utf8")).toBe("acli worker ");
});

test("preserve an explicit route fragment and query in the recovered identity", () => {
  const route = "/orders?tab=in%20progress#active";
  const summary = cli("plans", "seed", route, "--no-sync", "--name", "demo");
  expect(summary.status, summary.stderr).toBe(0);
  const reply = cli("plans", "demo", "--inspect");
  expect(JSON.parse(reply.stdout.split("\n")[1] ?? "").target).toBe(route);
  expect(summary.stdout).toContain(reply.stdout);
});

test("a ticket without targets skips refresh and preserves a verified generation and the gap", () => {
  writeFileSync(join(cwd, "issue.txt"), JSON.stringify({ summary: "Check the checkout" }));
  const seedTicket = (id: string, ...args: string[]) =>
    cli("context", "DEMO-1", "--paste", "@issue.txt", "--seed", id, ...args).stdout;
  expect(seedTicket("empty")).toContain("generation=unavailable");
  expect(existsSync(file("map.db"))).toBe(false);
  cli("context", "/orders", "--seed", "mapped");
  const first = seedTicket("fresh");
  const generation = first.match(/generation=([a-f0-9]{64})$/m)?.[1];
  expect(generation).toBeTruthy();
  expect(first).toContain("no specific source target");
  const count = readFileSync(join(cwd, "calls"), "utf8");
  expect(seedTicket("saved", "--no-sync")).toContain(`generation=${generation}`);
  expect(cli("plans", "saved", "--inspect").stdout).toContain(generation);
  expect(readFileSync(join(cwd, "calls"), "utf8")).toBe(`${count}worker `);
  expect(
    JSON.parse(cli("context", "/orders", "--details", "--no-sync").stdout.split("\n")[1] ?? ""),
  ).toMatchObject({
    generation,
  });
  const db = connectMap(file("map.db"));
  try {
    db.exec("UPDATE meta SET value='0' WHERE key='extraction_revision'");
  } finally {
    db.close();
  }
  expect(seedTicket("stale", "--no-sync")).toContain("generation=unavailable");
  expect(cli("context", "/orders", "--seed", "bad", "--no-sync").stdout).toContain("generation=unavailable");
  expect(readFileSync(join(cwd, "calls"), "utf8")).toBe(count + "worker ".repeat(4));
}, 10000);

test.each([
  [{ steps: "" }, /Add steps/],
  [{ pages: [] }, /Use a Page/],
] as const)("a rejected batch saves neither answer until the author corrects %j", (missing, reason) => {
  expect(cli("plans", "seed", "/orders", "--name", "demo", "--no-sync").status).toBe(0);
  const write = (op: string, record: unknown) => cli("plans", op, "demo", "--record", JSON.stringify(record));
  const first = {
    id: "A",
    status: "UNCONFIRMED",
    priority: "P1",
    intent: "CHECK BEHAVIOR",
    obligation_ids: ["list"],
    pages: ["/orders"],
    steps: "Open orders",
    source: "Suggestion",
    expected: "List visible",
  };
  const second = { ...first, id: "B", steps: "Open filters", expected: "Filters visible" };
  const draft = {
    obligations: [{ id: "list", text: "Check list and filters", origin: "ai", page: "/orders" }],
    cases: [first, { ...second, ...missing }],
    final: true,
  };
  expect(write("save", draft).status).toBe(0);
  const answers = [first, second].map(({ id, expected }) => ({ id, expected, source: "User" }));
  const rejected = write("confirm", answers);
  expect(rejected.status).toBe(1);
  expect(rejected.stderr).toMatch(reason);
  expect(cli("plans", "demo").status).toBe(0);
  const markdown = () => readFileSync(file("plans/demo.md"), "utf8");
  expect(markdown().match(/### [AB] · P1 · UNCONFIRMED/g)).toHaveLength(2);
  expect(write("save", { cases: [second], final: true }).status).toBe(0);
  expect(write("confirm", answers).status).toBe(0);
  expect(markdown().match(/### [AB] · P1 · PLANNED/g)).toHaveLength(2);
});

test("help examples create a split request, select it and accept the documented decision", () => {
  const lines = cli("plans", "--help").stdout.split("\n");
  const edit = lines.find((l) => l.startsWith("plans save"))?.split("'")[1] ?? "";
  expect(cli("context", "--request", "Title visible. Tax appears.", "--seed", "order").status).toBe(0);
  const saved = cli("plans", "save", "order", "--record", edit);
  expect(saved.status, saved.stderr).toBe(0);
  expect(saved.stdout).not.toContain("REQ1.1");
  for (const cmd of ["bug-hunt", "test"]) {
    const preview = cli("plans", "start", "order", "--command", cmd, "--emit-only");
    expect(preview.status, preview.stderr).toBe(0);
    expect(preview.stdout).toContain(cmd);
  }
  const started = cli("plans", "start", "order", "--command", "test", "--run", "trial");
  expect(started.status, started.stderr).toBe(0);
  const report = cli("report", "--help").stdout.split("\n");
  const accepted = cli("report", "trial", "--record", report.find((l) => l.startsWith("[")) ?? "");
  expect(accepted.status, accepted.stderr).toBe(0);
  expect(
    JSON.parse(report.find((l) => l.startsWith("report trial --record"))?.split("'")[1] ?? ""),
  ).toMatchObject({ case: "title", kind: "assessment" });
}, 20000);
