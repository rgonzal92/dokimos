import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright-core";
import * as v from "valibot";
import { beforeAll, expect, test } from "vitest";
import { execute } from "../src/browser/recorded.ts";
import { LivePage } from "../src/browser/session.ts";
import { loadConfig } from "../src/core/config.ts";
import { trustWorkspace } from "../src/core/files.ts";
import type { JourneyStep } from "../src/core/journey.ts";
import { act } from "../src/core/models.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { getLocator, intentNames, isSource, locate, replaceSourceSeeds } from "../src/store/navigation.ts";
import { record, startRun } from "../src/store/report.ts";
import { specEvidence } from "../src/store/spec.ts";
import { browserPath } from "./browser-path.ts";

const html = {
  "/orders": `<input data-testid="search" aria-label="Search">
    <button onclick="location.href='/result'">Find</button>
    <details open><summary id="toggle">Options</summary></details>
    <button data-testid="duplicate">Red</button><button data-testid="duplicate">Blue</button>
    <span id="echo">Mango-Zebra</span>
    <button id="menu" aria-expanded="true">Menu</button>
    <span class="status" id="before">Ready</span>
    <script>Object.defineProperty(document.querySelector(".status"), "innerText", {
      get() {
        this.outerHTML = '<span class="status" id="after">Changed</span>';
        return "Ready";
      }
    });</script>`,
  "/result": '<iframe id="outer" src="/widget"></iframe>',
  "/widget": '<iframe id="inner" src="/detail"></iframe>',
  "/detail": '<button id="print">Print</button>',
};
let page: import("playwright-core").Page;
let live: LivePage, db: ReturnType<typeof connectMap>, root: string;
beforeAll(async () => {
  root = mkdtempSync(join(tmpdir(), "export-test-"));
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  const config = join(root, ".dokimos/config.toml");
  writeFileSync(
    config,
    '[policy]\nenvironment="isolated"\n[app]\nbase_url="https://example.test"\nrevision="abc"\n',
    { mode: 0o600 },
  );
  const browser = await chromium.launch({ executablePath: browserPath, headless: false });
  page = await browser.newPage();
  await page.route("**/*", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/moved")
      return route.fulfill({
        contentType: "text/html",
        body: `${html["/orders"]}<script>history.replaceState(null,'','/orders')</script>`,
      });
    return route.fulfill({ contentType: "text/html", body: html[path as keyof typeof html] ?? "" });
  });
  db = connectMap(join(root, ".dokimos/map.db"));
  let id = 0;
  trustWorkspace(root);
  live = new LivePage(page, loadConfig(config), db, () => ++id, root, { temporary: true });
  return async () => {
    await live.close();
    await browser.close();
    db.close();
    rmSync(root, { recursive: true, force: true });
  };
});

async function run(steps: unknown[], snapshot_id?: string, burst = false, pages = ["/orders", "/result"]) {
  const id = "b.aabbccddeeff.demo";
  let evidence: JourneyStep[] = [];
  const out = await live.executeRecorded(v.parse(act, { steps, snapshot_id, run_id: id, burst }), {
    id,
    pages,
    claim: () => true,
    recorded: (journey) => {
      evidence = journey;
    },
  });
  expect(JSON.stringify(out)).not.toContain("signature");
  return { result: out.result, evidence };
}

test("navigating clicks keep their starting Page and omit query secrets and field values", async () => {
  await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }] }));
  const { result, evidence } = await run([
    { op: "goto", target: "/orders?account=never-show-this" },
    { op: "fill", target: "testid:search", value: "never-show-this" },
    { op: "click", target: "role:button:Find" },
  ]);
  expect(result?.ok, JSON.stringify(result)).toBe(true);
  expect(result?.matched_route).toBe("/result");
  expect(evidence).toMatchObject(["goto", "fill", "click"].map((op) => ({ op, route: "/orders" })));
  expect(JSON.stringify(evidence)).not.toContain("never-show-this");
  const page = locate(db, "/orders")[1];
  const anchors = evidence.slice(1).map((s) => getLocator(db, page, s.intent ?? ""));
  expect(anchors).toMatchObject([{ test_id: "search" }, { aria_role: "button", aria_name: "Find" }]);
  for (const a of anchors) expect(a && isSource(db, a)).toBe(false);
  expect(intentNames(db, page).some((intent) => intent.startsWith(":observed:"))).toBe(false);
});

test("a failed Snapshot Ref check saves the verified nested frames for the assertion", async () => {
  const go = await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/result" }], snapshot: true }));
  const image = go.result?.snapshot ?? "";
  const snapshot = image.match(/snapshot=(s\d+)/)?.[1];
  const target = image.match(/(f\d+e\d+) button Print/)?.[1];
  expect(target, image).toBeDefined();
  const { result, evidence } = await run([{ op: "check", target, value: "disabled" }], snapshot);
  expect(result?.check_failed, JSON.stringify(result)).toBe(true);
  expect(evidence).toMatchObject([{ op: "check", route: "/result", value: "disabled" }]);
  const anchor = getLocator(db, locate(db, "/result")[1], evidence[0]?.intent ?? "");
  expect(anchor).toMatchObject({ frame_chain: "#outer >> #inner", aria_role: "button", aria_name: "Print" });
});

test.each([
  ["css:#toggle", "expanded"],
  ["role:button:Red", "visible"],
])(
  "a successful UI check on %s with no equivalent unique assertion omits the whole journey",
  async (target, value) => {
    await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }] }));
    const { result, evidence } = await run([
      { op: "check", target: "css:#menu", value: "expanded" },
      { op: "check", target, value },
    ]);
    expect(result?.ok, JSON.stringify(result)).toBe(true);
    expect(evidence).toEqual([]);
  },
);

test("the Run Report links a live check to its saved intent without exposing internal steps", async () => {
  const ledger = connectLedger(join(root, ".dokimos/ledger.db"));
  const criteria = ["Menu expanded"],
    pages = ["/orders"];
  const cases = [{ id: "C1", intent: "CHECK BEHAVIOR", criteria, pages, prerequisites: ["Viewer"] }];
  const start = { kind: "start", command: "test", ticket: "ORD-3", criteria, pages, cases, selected: ["C1"] };
  const binding = { case: "C1", attempt: 1 };
  const decision = {
    ...binding,
    kind: "decision",
    rule: "Current",
    note: "Viewer verified",
    expected: criteria[0],
    source: "User this run",
    authorized: true,
    verified: true,
  };
  const issue = { ...binding, kind: "batch", revision: "abc", record: "order1" };
  try {
    startRun(ledger, "trial", start, root);
    const { batch } = record(ledger, "trial", [decision, issue], { workspace: root });
    await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }], snapshot: true }));
    const steps = [
      { op: "wait", target: "role:button:Menu", save_as: "menu" },
      { op: "hover", target: "menu" },
      { op: "press", target: "menu", value: "Escape" },
      { op: "check", target: "menu", value: "expanded" },
    ];
    const out = await execute(live, v.parse(act, { run_id: batch, steps, screenshot: true }), root);
    expect(out.result?.ok, JSON.stringify(out)).toBe(true);
    expect(JSON.stringify(out)).not.toContain("signature");
    const assessment = {
      ...binding,
      kind: "assessment",
      batch,
      actual: criteria[0],
      decisive: true,
      conclusion: "match",
    };
    record(ledger, "trial", assessment, { workspace: root });
    const proof = specEvidence(root, "trial");
    expect(proof.verdict).toBe("PASS");
    expect(proof.steps).toMatchObject(steps.map(({ op }) => ({ step: { op, intent: "menu" } })));
  } finally {
    ledger.close();
  }
});

test("a passing check does not promote a source-only intent to browser evidence", async () => {
  await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }] }));
  const seed = {
    page_id: locate(db, "/orders")[1],
    intent: "sourceMenu",
    frame_chain: "",
    test_id: null,
    aria_role: "button",
    aria_name: "Menu",
    stable_selector: "#menu",
  };
  replaceSourceSeeds(db, { controls: [seed] }, 1);
  const { result, evidence } = await run([{ op: "check", target: seed.intent, value: "expanded" }]);
  expect(result?.ok, JSON.stringify(result)).toBe(true);
  expect(isSource(db, seed)).toBe(true);
  expect(evidence).toEqual([]);
});

test.each([false, true])(
  "a busy map keeps the live action successful and omits its unsaved locator (burst %s)",
  async (burst) => {
    await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }], snapshot: true }));
    const writer = connectMap(join(root, ".dokimos/map.db"));
    try {
      writer.exec("BEGIN IMMEDIATE");
      const { result, evidence } = await run(
        [{ op: "hover", target: "css:#menu", save_as: "busy" }],
        undefined,
        burst,
      );
      expect(result?.ok, JSON.stringify(result)).toBe(true);
      expect(evidence).toEqual([]);
    } finally {
      writer.close();
    }
  },
);

test("a text check keeps its result without attributing it to a replacement element", async () => {
  await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }] }));
  const { result, evidence } = await run([{ op: "check", target: "css:.status", value: "text=Ready" }]);
  expect(result?.ok, JSON.stringify(result)).toBe(true);
  const changed = await live.execute(
    v.parse(act, { steps: [{ op: "check", target: "css:#after", value: "visible" }] }),
  );
  expect(changed.result?.ok).toBe(true);
  expect(evidence).toEqual([]);
});

test("redirects and reflected form values leave no exportable steps", async () => {
  await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }] }));
  const first = await run([{ op: "goto", target: "/moved" }], undefined, false, ["/orders", "/moved"]);
  expect(first.result?.ok, JSON.stringify(first)).toBe(true);
  expect(first.evidence).toEqual([]);
  const second = await run([
    { op: "fill", target: "testid:search", value: "Mango-Zebra" },
    { op: "check", target: "css:#echo", value: "text=Mango-Zebra" },
  ]);
  expect(second.result?.ok).toBe(true);
  expect(second.evidence).toEqual([]);
});

test("two Save checks on the same page keep separate evidence for the page and dialog", async () => {
  await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }] }));
  const names = new Set<string>();
  for (const outer of ["main", 'dialog open id="edit"']) {
    await page.setContent(`<${outer}><button>Save</button>`);
    const { result, evidence } = await run([{ op: "check", target: "role:button:Save", value: "enabled" }]);
    expect(result?.ok).toBe(true);
    expect(evidence).toHaveLength(1);
    const name = evidence[0]?.intent;
    if (name) names.add(name);
  }
  expect(names.size).toBe(2);
});
