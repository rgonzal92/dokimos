import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { connectLedger } from "../src/store/db.ts";
import { allowUnrecorded, importRun, readRun, startRun } from "../src/store/report.ts";
import { report } from "../src/surface/report/index.ts";

function workspace() {
  const root = mkdtempSync(join(tmpdir(), "hunt-scope-"));
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  const db = connectLedger(join(root, ".dokimos/ledger.db"));
  onTestFinished(() => {
    db.close();
    rmSync(root, { recursive: true, force: true });
  });
  return { db, root };
}

const fifteen = [...Array.from({ length: 14 }, (_, i) => `/page${i}`), "web:/orders/:id"];
const sixteen = [...fifteen, "admin:/orders/:id"];
function hunt(...rows: string[][]) {
  const cases = rows.map((pages, i) => ({
    id: `C${i + 1}`,
    intent: "CHECK BEHAVIOR",
    criteria: [],
    pages,
    prerequisites: [],
  }));
  return {
    kind: "start",
    command: "bug-hunt",
    ticket: "QA-42",
    criteria: [],
    pages: rows.flat(),
    cases,
    selected: cases.map((c) => c.id),
  };
}

function separateCases(pages: string[]) {
  return hunt(...pages.map((page) => [page]));
}

test.each([
  ["one case", hunt],
  ["separate cases", separateCases],
] as const)("a hunt across applications stops at fifteen Pages in %s", (_, selection) => {
  const { db, root } = workspace();
  expect(() => startRun(db, "trial", selection(sixteen), root)).toThrow(/15 distinct Pages.*Gap/);
  expect(readRun(db, "trial")).toEqual([]);
  allowUnrecorded(db);
  const start = selection(fifteen);
  startRun(db, "trial", start, root);
  expect(readRun(db, "trial")).toMatchObject([start]);
});

test("a blocked sixteenth Page stops a manual hunt before GitLab or Jira reads", async () => {
  const { db, root } = workspace();
  writeFileSync(
    join(root, ".dokimos/config.toml"),
    `[app]
base_url="https://app.example.test"
[jira]
project_key="QA"
trusted_criteria_site="https://jira.example.test"
trusted_criteria=["section"]
[[gitlab.components]]
host="gitlab.example.test"
project="team/web"
environment="staging"
id="web"
`,
    { mode: 0o600 },
  );
  const requests: string[] = [];
  const open = (data: unknown) =>
    report(["manual", "--record", JSON.stringify(data)], "", root, undefined, {
      versions: () => {
        requests.push("GitLab");
        return { components: [], unrecorded: { web: "unavailable" }, notes: {} };
      },
      jira: () => {
        requests.push("Jira");
        return JSON.stringify({
          key: "QA-42",
          self: "https://jira.example.test/rest/api/3/issue/QA-42",
          fields: { summary: "Check orders" },
        });
      },
    });
  const start = separateCases(sixteen);
  const cases = start.cases.map((c) => (c.id === "C16" ? { ...c, blocked: true } : c));
  await expect(open({ ...start, cases })).rejects.toThrow(/15 distinct Pages.*Gap/);
  expect(requests).toEqual([]);
  expect(readRun(db, "manual")).toEqual([]);
  allowUnrecorded(db);
  await open({ ...start, cases, selected: start.selected.slice(0, 15) });
  expect(requests.toSorted()).toEqual(["GitLab", "Jira"]);
  expect(readRun(db, "manual")).toMatchObject([{ cases, jira: { site: "https://jira.example.test" } }]);
});

test("aliases share the fifteenth Page while unselected and outside work stay visible", async () => {
  const { db, root } = workspace();
  const inventory = hunt(fifteen, ["web:/orders/:order/"], ["/receipts", "admin:/orders/:id"]);
  const start = {
    ...inventory,
    pages: [...inventory.pages, "/returns"],
    selected: ["C2", "C1"],
    outside_browser: ["Check refunds by API"],
  };
  startRun(db, "trial", start, root);
  expect(readRun(db, "trial")).toMatchObject([start]);
  const text = await report(["trial"], "", root);
  expect(text).toContain('"web:/orders/:id":["C2","C1"]');
  expect(text).toContain("admin:/orders/:id uncovered");
  expect(text).toContain("/receipts uncovered");
  expect(text).toContain("/returns uncovered");
  expect(text).toContain('"Outside-Browser Checks":["Check refunds by API"]');
});

test.each(["run", "test"])("the hunt limit leaves a sixteen-Page %s intact", (command) => {
  const { db, root } = workspace();
  const start = { ...hunt(sixteen), command };
  startRun(db, "trial", start, root);
  expect(readRun(db, "trial")).toMatchObject([start]);
});

test("a previous hunt with sixteen selected Pages imports and renders unchanged", async () => {
  const { db, root } = workspace();
  const start = separateCases(sixteen);
  importRun(db, "old", [start]);
  expect(readRun(db, "old")).toEqual([start, { kind: "finish", imported: true, active: false }]);
  expect(await report(["old"], "", root)).toContain("## C16 · BLOCKED");
  allowUnrecorded(db);
});
