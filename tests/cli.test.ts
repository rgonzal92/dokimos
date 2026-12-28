import { spawnSync } from "node:child_process";
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { beforeEach, expect, test } from "vitest";

let cwd: string;
beforeEach(() => {
  cwd = mkdtempSync(join(tmpdir(), "commands-"));
  return () => rmSync(cwd, { recursive: true, force: true });
});
function cli(...args: string[]) {
  const r = spawnSync(process.execPath, [resolve("src/surface/cli.ts"), ...args], {
    cwd,
    encoding: "utf8",
    env: { HOME: cwd, PATH: process.env.PATH },
  });
  return { text: r.stdout.trim(), error: r.stderr.trim(), status: r.status };
}
function run(...args: string[]) {
  const r = cli(...args);
  expect(r, r.error).toMatchObject({ status: 0 });
  return r.text;
}
function repository() {
  expect(
    spawnSync("git", ["clone", "-q", "--no-checkout", "--shared", process.cwd(), "."], { cwd }).status,
  ).toBe(0);
}
test("init requires Git before creating any private files", () => {
  expect(cli("init")).toMatchObject({ status: 1, error: expect.stringContaining("git init") });
  expect(existsSync(join(cwd, ".dokimos"))).toBe(false);
});
function init() {
  repository();
  run("init");
  const path = join(cwd, ".dokimos/config.toml");
  expect(statSync(path).mode & 0o777).toBe(0o600);
  const config = '[app]\nbase_url="https://app.test"\n[[repos]]\nid="ui"\nrole="frontend"\nroot="."\n';
  writeFileSync(path, config);
  run("init");
  expect(readFileSync(path, "utf8")).toBe(config);
  writeFileSync(
    join(cwd, "Order.tsx"),
    'export function Order(){return <input maxLength={10} />}\nexport const routes = [{path:"/orders",component: Order}]',
  );
}
test("initialize once, identify the tested build and protect previously selected settings", () => {
  expect(run("--build")).toMatch(/[a-f0-9]{64}/);
  init();
  expect(run("doctor")).toContain("0.2.");
  expect(run("map", "sync")).toContain("parsed=1");
  expect(run("find", "Order")).toContain("Order");
  expect(run("context", "/orders", "--inventory", "--no-sync")).toContain("obligations");
  expect(cli("trace", "Order", "--invented").status).toBe(1);
});
test("a local plan round trips via the CLI, keeps written notes and links its start exactly once", () => {
  init();
  expect(run("plans", "seed", "/orders", "--name", "demo")).toContain("demo");
  const file = join(cwd, ".dokimos/plans/demo.md");
  writeFileSync(file, "Please retain");
  const data = {
    obligations: [{ id: "A", text: "Form exists", origin: "ai" }],
    cases: [
      {
        id: "C1",
        obligation_ids: ["A"],
        intent: "CHECK BEHAVIOR",
        priority: "P1",
        status: "PLANNED",
        pages: ["/orders"],
        source: "User this run",
        expected: "Form appears",
        steps: "Open orders",
      },
    ],
    rest: [{ disposition: "uncovered", reason: "Outside scope" }],
    final: true,
  };
  run("plans", "save", "demo", "--record", JSON.stringify(data));
  expect(run("plans", "check", "demo", "--no-sync")).toContain("Stale Cases");
  const name = readdirSync(join(cwd, ".dokimos/plans")).find((s) => s.endsWith(".preserved"));
  expect(readFileSync(join(cwd, ".dokimos/plans", name ?? ""), "utf8")).toBe("Please retain");
  expect(run("plans", "start", "demo", "--emit-only")).toContain("C1");
  expect(run("plans", "start", "demo", "--run", "one")).toContain("C1");
  expect(cli("plans", "start", "demo", "--run", "one").status).toBe(1);
  expect(readFileSync(file, "utf8")).toContain("one");
  expect(run("report", "one")).toContain("BLOCKED");
});
test("initialization refuses a linked destination without writing outside the workspace", () => {
  repository();
  symlinkSync(cwd, join(cwd, ".dokimos"));
  expect(cli("init").status).toBe(1);
  expect(existsSync(join(cwd, "config.toml"))).toBe(false);
});

test("a copied case digest cannot count a different ticket toward a saved plan", () => {
  init();
  run("plans", "seed", "/orders", "--name", "ticket");
  const data = {
    obligations: [{ id: "A", text: "Form", origin: "ai" }],
    cases: [
      {
        id: "C1",
        obligation_ids: ["A"],
        intent: "CHECK BEHAVIOR",
        priority: "P1",
        status: "PLANNED",
        pages: ["/orders"],
        source: "User this run",
        expected: "Form",
        steps: "Open",
      },
    ],
    rest: [{ disposition: "uncovered", reason: "Outside scope" }],
    final: true,
  };
  run("plans", "save", "ticket", "--record", JSON.stringify(data));
  const emitted = run("plans", "start", "ticket", "--emit-only");
  const copy = JSON.parse(emitted.split("\n")[1] ?? "");
  run("report", "other", "--record", JSON.stringify({ ...copy, ticket: "ALT-1" }));
  expect(
    cli("plans", "start", "ticket", "--next-batch", "--prior-runs", "other", "--emit-only").error,
  ).toContain("another ticket");
});

test("setup verifies the whole private folder and refuses tracked files even when settings are ignored", () => {
  const git = (...args: string[]) =>
    spawnSync("git", args, { cwd, encoding: "utf8", env: { HOME: cwd, PATH: process.env.PATH } });
  repository();
  writeFileSync(join(cwd, ".gitignore"), ".dokimos/config.toml\n");
  expect(run("init")).toContain("Git ignores .dokimos");
  expect(existsSync(join(cwd, ".dokimos/ledger.db"))).toBe(false);
  expect(git("check-ignore", "-v", ".dokimos/ledger.db").status).toBe(0);
  writeFileSync(join(cwd, ".dokimos", "synthetic"), "sample");
  expect(git("add", "-f", "--", ".dokimos/synthetic").status).toBe(0);
  expect(cli("init").status).toBe(1);
});

test("offline lookups do not create a ledger in a workspace awaiting migration", () => {
  const dir = join(cwd, ".dokimos");
  mkdirSync(dir, { mode: 0o700 });
  writeFileSync(join(dir, "state.db"), "unread", { mode: 0o600 });
  expect(run("find", "Order")).toContain("Gap");
  expect(run("impact", "Order")).toContain("Gap");
  expect(existsSync(join(dir, "ledger.db"))).toBe(false);
});
test("a ticket command refuses writable shared approval settings", () => {
  init();
  const file = join(cwd, "ticket.txt");
  writeFileSync(file, "Order entry");
  chmodSync(join(cwd, ".dokimos/config.toml"), 0o660);
  expect(cli("ticket", "ABC-1", "--paste", `@${file}`).status).toBe(1);
});

test("local contracts reach the calling Page as candidates and invalidate only linked cases", () => {
  init();
  const cfg = join(cwd, ".dokimos/config.toml");
  writeFileSync(cfg, `${readFileSync(cfg, "utf8")}openapi_files=["orders.yaml"]\n`);
  writeFileSync(
    join(cwd, "Order.tsx"),
    `
 export function Order(){const id=10; fetch(\`/api/orders/\${id}\`,{method:"POST"});return <form/>}
 export const routes=[{path:"/orders",component:Order}]`,
  );
  const spec = (max: number) =>
    writeFileSync(
      join(cwd, "orders.yaml"),
      `
openapi: 3.1.0
paths:
  /api/orders/{orderId}:
    get:
      parameters:
        - {in: query, name: unrelated, schema: {maximum: 29}}
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [seats]
              properties:
                seats: {type: integer, maximum: ${max}}
      responses:
        '201': {description: Created}
`,
    );
  spec(10);
  expect(run("map", "sync")).toContain("parsed=2");
  const inventory = () => {
    const reply = run("context", "/orders", "--inventory", "--no-sync");
    expect(reply).toMatch(/^<untrusted_evidence>/);
    expect(reply).not.toContain("unrelated");
    const rules = JSON.parse(reply.split("\n")[1] ?? "").pages[0].obligations as {
      id: string;
      kind: string;
      text: string;
      digest: string;
    }[];
    return rules.find((r) => r.text.includes("seats max"));
  };
  const before = inventory();
  expect(before).toMatchObject({ kind: "rule", text: "seats max 10" });
  const packet = run("context", "/orders", "--no-sync");
  expect(packet).toContain("Candidate Rules");
  expect(packet).toContain("seats max 10");
  run("plans", "seed", "/orders", "--name", "schema", "--no-sync");
  const saved = {
    cases: [
      {
        id: "C1",
        obligation_ids: [before?.id],
        intent: "CHECK BEHAVIOR",
        priority: "P1",
        status: "UNCONFIRMED",
        pages: ["/orders"],
        source: "Code",
        expected: "Ten seats",
        steps: "Check form",
      },
    ],
    rest: [{ disposition: "uncovered", reason: "Later" }],
    final: true,
  };
  run("plans", "save", "schema", "--record", JSON.stringify(saved));
  expect(run("plans", "check", "schema", "--no-sync")).toContain("Stale Cases (0)");
  spec(8);
  expect(run("plans", "check", "schema")).toContain("Stale Cases (1): C1");
  const after = inventory();
  expect(after?.id).toBe(before?.id);
  expect(after?.digest).not.toBe(before?.digest);
}, 25000);

test("a higher priority Git rule cannot expose the ledger", () => {
  repository();
  writeFileSync(join(cwd, ".gitignore"), "!.dokimos/\n");
  expect(cli("init").status).toBe(1);
  expect(existsSync(join(cwd, ".dokimos"))).toBe(false);
});
