import { hash } from "node:crypto";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { checkPlan, confirm, seed, update } from "../src/core/plan/index.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { citationStatus, citations, readPlan, savePlan } from "../src/store/plans.ts";
import { discoveryCommand } from "./discovery-command.ts";

const page = "/orders";
const citation = {
  page: "ui:/orders",
  file: "ui:orders.spec.ts",
  line: 2,
  declaration: 1,
  revision: "abc",
  check: "expect(title).toBeVisible()",
};
const automated = { ids: ["title"], disposition: "automated", citation };
const obligations = [{ id: "title", text: "Show title", origin: "jira", page }];
const base = seed("test", page, {}, { now: 1, build: "dev" });
function draft() {
  return update(base, { obligations, dispositions: [automated] }, () => true);
}

test("a draft can retain unverified automation until the next final save", () => {
  const edited = update(draft(), { notes: ["Review"] });
  expect(edited.final).toBe(false);
  expect(() => update(edited, { final: true })).toThrow(/assertion/);
  const final = update(edited, { final: true }, (c) => c.revision === "abc");
  expect(final.final).toBe(true);
  expect(() => update(final, { final: true }, () => false)).toThrow(/assertion/);
});

const suggestion = {
  id: "A",
  priority: "P1",
  status: "UNCONFIRMED",
  intent: "CHECK BEHAVIOR",
  obligation_ids: ["title"],
  pages: [page],
  steps: "Open orders",
};
const answers = [{ id: "A", source: "User", expected: "Title visible" }];

test("confirming a final plan needs current evidence to apply an answer", () => {
  const plan = update(draft(), { cases: [suggestion] });
  expect(confirm(plan, answers).cases[0]?.status).toBe("PLANNED");
  const final = update(plan, { final: true }, () => true);
  expect(() => confirm(final, answers)).toThrow(/assertion/);
  expect(final.cases[0]?.status).toBe("UNCONFIRMED");
  expect(confirm(final, answers, [], () => true).cases[0]?.status).toBe("PLANNED");
});

test("withdrawing automation removes its citation and older copies cannot mark a later case stale", () => {
  const next = update(draft(), {
    dispositions: [{ ids: ["title"], disposition: "deferred", reason: "Review" }],
    final: true,
  });
  const row = next.obligations[0];
  expect(row?.citation).toBeUndefined();
  const linked = update(next, { cases: [suggestion] });
  const legacy = { ...linked, obligations: linked.obligations.map((o) => ({ ...o, citation })) };
  expect(checkPlan(legacy, {})).toMatchObject({ changed: [], stale: [] });
});

test("a ready case may replace obsolete automation only on the matching Page", () => {
  const dispositions = [{ ids: ["title"], disposition: "covered" }];
  const ready = { ...suggestion, ...answers[0], status: "PLANNED" };
  const replace = (pages: string[]) =>
    update(draft(), { cases: [{ ...ready, pages }], dispositions, final: true });
  expect(() => replace(["/wrong"])).toThrow(/Page/);
  const row = replace([page]).obligations[0];
  expect(row?.disposition).toBe("covered");
  expect(row?.citation).toBeUndefined();
});

test.each([undefined, { ...citation, check: "" }, { ...citation, page: "ui:/cart" }])(
  "new and retained automation need the right Page and assertion even if the file is current (%j)",
  (invalid) => {
    const dispositions = [{ ...automated, citation: invalid }];
    expect(() => update(base, { obligations, dispositions }, () => true)).toThrow(/assertion/);
    const plan = draft();
    for (const row of plan.obligations) row.citation = invalid;
    expect(() => update(plan, { final: true }, () => true)).toThrow(/assertion/);
  },
);

test("a final replacement needs proof only for its new revision", () => {
  const dispositions = [{ ...automated, citation: { ...citation, revision: "new" } }];
  const plan = update(draft(), { dispositions, final: true }, (c) => c.revision === "new");
  expect(plan.obligations[0]?.citation?.revision).toBe("new");
  expect(plan.final).toBe(true);
});

function workspace() {
  const cwd = mkdtempSync(join(tmpdir(), "proof-"));
  const dir = join(cwd, ".dokimos");
  mkdirSync(dir, { mode: 0o700 });
  const db = connectLedger(join(dir, "ledger.db"));
  onTestFinished(() => {
    db.close();
    rmSync(cwd, { recursive: true, force: true });
  });
  const cli = (...args: string[]) => discoveryCommand(cwd, ["plans", ...args], {});
  return { cwd, dir, db, cli };
}

test("reading and inspecting a legacy final plan repair missing confirmation without a map", () => {
  const { db, cli } = workspace();
  const plan = { ...draft(), final: true, cases: [{ ...suggestion, status: "PLANNED" }] };
  db.prepare("INSERT INTO plans(plan_id,seeded_ms,details) VALUES(?,?,?)").run(
    "test",
    1,
    JSON.stringify(plan),
  );
  expect(readPlan(db, "test").cases[0]).toMatchObject({ status: "UNCONFIRMED", requested: true });
  const inspected = cli("test", "--inspect");
  expect(inspected.status, inspected.stderr).toBe(0);
  expect(inspected.stdout).toContain('"plan_id":"test"');
});

function index(cwd: string, dir: string, revision: string) {
  writeFileSync(
    join(dir, "config.toml"),
    '[app]\nbase_url="https://app.test"\n[[repos]]\nid="ui"\nrole="frontend"\nroot="."\n',
  );
  const map = connectMap(join(dir, "map.db"));
  try {
    map.prepare("INSERT INTO repos VALUES('ui',?,'frontend',null,1)").run(cwd);
    map
      .prepare(
        "INSERT INTO indexed_files(repo_id,rel_path,blake3_hash,lang,last_synced_ms) VALUES('ui','orders.spec.ts',?,'ts',1)",
      )
      .run(revision);
    map
      .prepare("INSERT INTO code_nodes VALUES(2,1,'test','Title','',1,?)")
      .run(JSON.stringify({ checks: [[2, citation.check]] }));
    map.exec(`INSERT INTO pages(page_id,route_pattern,churn_30d) VALUES(1,'/orders',0);
      INSERT INTO code_nodes VALUES(1,1,'route','/orders','',1,'{}');
      INSERT INTO page_nodes VALUES(1,1);
      INSERT INTO code_edges VALUES(2,1,'visits');`);
  } finally {
    map.close();
  }
}

test("changing a cited file rejects final saves and answers without changing the ledger", () => {
  const { db, cli, cwd, dir } = workspace();
  const file = join(cwd, "orders.spec.ts");
  const content = `test("Title", () => {\n${citation.check}\n})`;
  const revision = hash("sha256", content);
  index(cwd, dir, revision);
  writeFileSync(file, content);
  const dispositions = [{ ...automated, citation: { ...citation, revision } }];
  savePlan(db, base);
  const saved = cli(
    "save",
    "test",
    "--record",
    JSON.stringify({ obligations, dispositions, cases: [suggestion], final: true }),
  );
  expect(saved.status, saved.stderr).toBe(0);
  const original = readPlan(db, "test");
  writeFileSync(file, "");
  const answer = () => cli("confirm", "test", "--record", JSON.stringify(answers));
  for (const result of [cli("save", "test", "--record", '{"final":true}'), answer()]) {
    expect(result.status).not.toBe(0);
    expect(result.stderr).toContain("assertion");
    expect(readPlan(db, "test")).toEqual(original);
  }
  writeFileSync(file, content);
  const confirmed = answer();
  expect(confirmed.status, confirmed.stderr).toBe(0);
  expect(readPlan(db, "test").cases[0]?.status).toBe("PLANNED");
});

test.each([
  { ids: ["title"], disposition: "automated" },
  { ...automated, outside: "manual" },
])("a new automated decision must supply its own citation and no outside category (%j)", (decision) => {
  expect(() => update(draft(), { dispositions: [decision] }, () => true)).toThrow();
});

test("twenty inaccessible files exhaust proof even when the next file has changed", () => {
  const { cwd, dir } = workspace();
  index(cwd, dir, hash("sha256", "before"));
  writeFileSync(join(cwd, "orders.spec.ts"), "after");
  const status = citationStatus(cwd);
  for (let i = 0; i < 20; i++) {
    const path = `blocked${i}.spec.ts`;
    mkdirSync(join(cwd, path));
    expect(status({ ...citation, file: `ui:${path}` })).toBe("unchecked");
  }
  expect(status(citation)).toBe("unchecked");
  expect(citationStatus(cwd)(citation)).toBe("changed");
});

test("restored bytes alone cannot prove an assertion from a different indexed revision", () => {
  const { cwd, dir } = workspace();
  index(cwd, dir, hash("sha256", "different"));
  writeFileSync(join(cwd, "orders.spec.ts"), "restored");
  const restored = { ...citation, revision: hash("sha256", "restored").slice(0, 16) };
  expect(citations(cwd)(restored)).toBe(false);
});
