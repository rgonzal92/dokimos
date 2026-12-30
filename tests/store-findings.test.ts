import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";
import { connectLedger, connectMap } from "../src/store/db.ts";
import * as findings from "../src/store/findings.ts";
import { pageWriter } from "../src/store/navigation.ts";

let dir: string, store: { map: ReturnType<typeof connectMap>; ledger: ReturnType<typeof connectLedger> };
beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "dokimos-findings-"));
  store = { map: connectMap(join(dir, "map.db")), ledger: connectLedger(join(dir, "ledger.db")) };
});
afterEach(() => {
  store.map.close();
  store.ledger.close();
  rmSync(dir, { recursive: true, force: true });
});

const first = {
  route: "/items/1/?filter=test",
  title: "Save failed",
  symptom: "Timeout",
  endpoint: "POST /api/1",
  http_status: 500,
};
test("repeat reports keep the original ID and evidence, while changed symptoms require a separate Finding", () => {
  const id = findings.addFinding(store, { ...first, screenshot_path: "first.png" }, () => 10);
  const again = findings.addFinding(
    store,
    { ...first, route: "https://example.test/items/9", title: " SAVE Failed!", endpoint: "post /api/22" },
    () => 20,
  );
  expect(again).toBe(id);
  expect(id).toBe("130769bbf3fb818e");
  const row = findings.findingDetail(store, id, () => undefined)?.fields;
  expect(row).toMatchObject({
    route: "/items/:id",
    first_seen_ms: 10,
    last_seen_ms: 20,
    screenshot_path: "first.png",
  });
  expect(findings.searchFindings(store, 'saving "timeout"')).toEqual([row]);
  expect(findings.searchFindings(store, '"*(')).toEqual([]);
  for (const change of [{ symptom: "Spinner" }, { ticket_key: "OTHER-1" }])
    expect(() => findings.addFinding(store, { ...first, ...change })).toThrow(/separate/);
  expect(() => findings.addFinding(store, { ...first, http_status: 999 })).toThrow(/HTTP/);
  expect(() => findings.addFinding(store, { ...first, title: " " })).toThrow(/title/);
  expect(findings.listFindings(store)).toEqual([row]);
  store.ledger.exec("DELETE FROM findings");
  expect(findings.searchFindings(store, "timeout")).toEqual([]);
});

test("legacy numeric groupings stay uncertain after a fixed step appears and disappears", () => {
  const old = findings.addFinding(store, first);
  const { map } = store;
  map.exec(`INSERT INTO repos(repo_id,root,role) VALUES('web','.','frontend');
    INSERT INTO indexed_files(repo_id,rel_path,blake3_hash,lang,last_synced_ms,module_json) VALUES('web','a.ts','hash','ts',1,NULL);
    INSERT INTO code_nodes VALUES(1,1,'component','Editor','save',1,NULL)`);
  const writePage = pageWriter(map);
  for (const route of ["/items/1", "/items/:item", "/area/:zone/2", "/area/1/:record", "/items/:item?/*"])
    map.prepare("INSERT INTO page_nodes VALUES(?,1)").run(writePage(route));
  expect(findings.refreshFindingRoutes(store)).toContain("/items/:id");
  expect(findings.findingDetail(store, old, () => undefined)?.fields.route).toBe("Page unknown");
  const add = (route: string) => findings.addFinding(store, { ...first, route });
  const fixed = add("/items/1"),
    record = add("/items/3"),
    tab = add("/items/3#tab");
  expect(new Set([fixed, record, old, tab, add("/items/:item?/*")]).size).toBe(5);
  expect(add("/items/alpha")).toBe(record);
  expect(findings.openFindingsForPage(store, "/items/abc#tab").map((item) => item.finding_id)).toEqual([tab]);
  const ambiguous = add("/area/1/2");
  expect(findings.findingDetail(store, ambiguous, () => undefined)?.fields.route).toBe("Page unknown");
  expect(add("/area/1/2")).not.toBe(ambiguous);
  map.exec("DELETE FROM pages WHERE route_pattern='/items/1'");
  findings.refreshFindingRoutes(store);
  expect(add("/items/2")).toBe(record);
  expect(findings.openFindingsForPage(store, "/items/2").map((item) => item.finding_id)).toEqual([record]);
});

const action = { trigger: "Save", dependency: "saveOrder" };
const makeProof = (batch: string, changes: Partial<findings.CaseEvidence> = {}): findings.CaseEvidence => ({
  batch,
  run: "original",
  case: "C1",
  route: "/items/:item",
  pages: ["web:/items/:id"],
  started_ms: 1,
  finished_ms: 2,
  screenshot: "one.png",
  digest: "a".repeat(64),
  verdict: "FAIL",
  actual: "Timeout",
  expected: "Saved",
  source: "User",
  checkpoint: "Tax",
  conditions: "Manager",
  revision: "A",
  record: "row1",
  environment: "staging",
  intent: "CHECK BEHAVIOR",
  ...changes,
});
const saved = new Map<string, findings.CaseEvidence>();
beforeEach(() => saved.clear());
const read = (batch: string) => saved.get(batch);
function record(evidence: findings.CaseEvidence, title = "Save failed") {
  saved.set(evidence.batch, evidence);
  return findings.recordFailure(
    store,
    { ...first, title, route: evidence.route, symptom: evidence.actual },
    { ...action, batch: evidence.batch },
    read,
  );
}

test("fingerprints suggest matches without merging independent failures or changed retries", () => {
  const original = makeProof("a");
  const { finding_id: id } = record(original);
  expect(record(original).finding_id).toBe(id);
  const independent = record(makeProof("b"));
  expect(independent.possible_match).toBe(id);
  expect(independent.finding_id).not.toBe(id);
  expect(() => record(original, "Changed")).toThrow(/differs/);
  const secondary = makeProof("c", {
    route: "/tax",
    pages: ["/tax"],
    finding: id,
    started_ms: 3,
    finished_ms: 4,
  });
  expect(record(secondary).finding_id).toBe(id);
  expect(findings.openFindingsForPage(store, "/tax").map((row) => row.finding_id)).toEqual([id]);
  expect(() => record({ ...secondary, batch: "other", conditions: "Viewer" })).toThrow(/separate/);
  const page = findings.findingDetail(store, id, read, { limit: 1 });
  expect(page).toMatchObject({ more: true, sightings: [{ batch: "a", proof: original }] });
  saved.set("c", { ...secondary, digest: "b".repeat(64) });
  expect(findings.findingDetail(store, id, read, { offset: 1 })).toMatchObject({
    more: false,
    sightings: [{ batch: "c", proof: null }],
  });
  saved.delete("a");
  expect(() => record({ ...secondary, batch: "last" })).toThrow(/evidence/i);
});

test.each([
  { verdict: "BLOCKED" },
  { pages: ["/items/:item?"] },
  { conditions: "unknown" },
  { checkpoint: "" },
] as const)("reject an unconfirmed failure or one from an unrelated Page (%j)", (change) => {
  expect(() => record(makeProof("bad", change))).toThrow(/confirmed failure/);
  expect(findings.listFindings(store)).toEqual([]);
});

function correction(key: string, batch: string, change: Partial<findings.CaseEvidence> = {}) {
  return makeProof(batch, {
    finding: key,
    run: "fixed",
    intent: "VERIFY FIX",
    verdict: "PASS",
    actual: "Saved",
    revision: "B",
    started_ms: 10,
    finished_ms: 11,
    deployment: { observed_ms: 9, correction: "fix", build: "dokimos-1" },
    ...change,
  });
}

function verify(key: string, checks: findings.CaseEvidence[]) {
  for (const check of checks) saved.set(check.batch, check);
  return findings.verifyFinding(
    store,
    key,
    { ...action, run: "fixed", environment: "staging" },
    { read, loadRun: () => checks },
  );
}

test("fixes need fresh evidence for every original record and Page and cannot replay after a recurrence", () => {
  const { finding_id: key } = record(makeProof("first"));
  record(makeProof("other", { finding: key, record: "row2" }));
  const fixed = correction(key, "ok");
  expect(verify(key, [fixed])).toMatchObject({ status: "OPEN", missing: ["/items/:id"] });
  const both = [fixed, correction(key, "ok2", { record: "row2" })];
  expect(verify(key, both)).toMatchObject({ status: "VERIFIED FIXED", covered: ["/items/:id"] });
  expect(findings.openFindingsForPage(store, "/items/1")).toEqual([]);
  expect(() => record(makeProof("late", { finding: key }))).toThrow(/fresh Case Evidence/);
  expect(findings.findingDetail(store, key, read)?.fields.status).toBe("VERIFIED FIXED");
  const again = makeProof("again", { finding: key, started_ms: 12, finished_ms: 13, revision: "B" });
  record(again);
  record(again);
  expect(verify(key, both).status).toBe("REOPENED");
  expect(findings.openFindingsForPage(store, "/items/2")).toHaveLength(1);
  expect(findings.findingDetail(store, key, read)?.states).toEqual(["OPEN", "VERIFIED FIXED", "REOPENED"]);
});

test("a changed report rolls back all saved sightings and the status transition", () => {
  const { finding_id: key } = record(makeProof("first"));
  let calls = 0;
  const fixed = correction(key, "ok");
  expect(() =>
    findings.verifyFinding(
      store,
      key,
      { ...action, run: "fixed", environment: "staging" },
      {
        read,
        loadRun: () => (calls++ === 0 ? [fixed] : []),
      },
    ),
  ).toThrow(/changed/);
  const detail = findings.findingDetail(store, key, read);
  expect(detail?.sightings).toHaveLength(1);
  expect(detail?.states).toEqual(["OPEN"]);
  expect(verify(key, [fixed]).status).toBe("VERIFIED FIXED");
});

test.each([
  { revision: "A" },
  { revision: "A " },
  { source: "Different" },
  { checkpoint: "Other" },
  { trigger: "Discard" },
  { conditions: "Viewer" },
  { environment: "live" },
  { intent: "CHECK BEHAVIOR" },
  { revision: "unknown" },
  { deployment: undefined },
  { pages: ["/other"] },
  { api: "POST" },
  { accessibility: "button" },
  { samples: 2 },
  { components: ["api", "web"] },
] as const)(
  "withhold verification if a required original condition changed or became unknown (%j)",
  (change) => {
    const original = {
      api: "GET",
      accessibility: "input",
      samples: 5,
      components: ["web", "api", "data"],
    };
    const linked = original.components;
    const deployment = rollout("B", "v1", linked);
    const initial = { ...deployment, revisions: { web: "A", api: "v1", data: "v1" }, observed_ms: 1 };
    const { finding_id: key } = record(makeProof("original", { ...original, deployment: initial }));
    expect(verify(key, [correction(key, "check", { ...original, deployment, ...change })]).status).toBe(
      "OPEN",
    );
    expect(
      verify(key, [correction(key, "next", { ...original, deployment, components: ["web", "data", "api"] })])
        .status,
    ).toBe("VERIFIED FIXED");
  },
);

test("configured revisions must match the run opening and postdate the latest failure", () => {
  const { finding_id: key } = record(makeProof("first"));
  expect(verify(key, [correction(key, "space", { revision: "A " })]).status).toBe("OPEN");
  const configured = {
    deployment: undefined,
    revision_source: "config",
    configured_revision: "B",
    run_started_ms: 9,
    build: "dokimos-1",
  } as const;
  for (const change of [
    { run_started_ms: 1 },
    { run_started_ms: 12 },
    { configured_revision: "C" },
    { build: "B" },
    { revision: "A", configured_revision: "A" },
  ]) {
    expect(verify(key, [correction(key, "bad", { ...configured, ...change })]).status).toBe("OPEN");
  }
  expect(verify(key, [correction(key, "good", configured)]).status).toBe("VERIFIED FIXED");
});

function rollout(web: string, api: string, linked = ["api"]) {
  return {
    observed_ms: 9,
    correction: "fix",
    build: "dokimos-1",
    revisions: { web, api, data: "v1" },
    linked_components: linked,
  };
}

test("the component carrying the correction must change, even when the primary component stays put", () => {
  const scope = { components: ["web", "api", "data"], fix_components: ["api"] };
  const { finding_id: key } = record(
    makeProof("first", { ...scope, revision: "v1", deployment: { ...rollout("v1", "v1"), observed_ms: 1 } }),
  );
  const check = (revision: string, api: string, linked?: string[]) =>
    correction(key, "again", {
      ...scope,
      components: ["web", "data", "api"],
      revision,
      deployment: rollout(revision, api, linked),
    });
  expect(verify(key, [check("v2", "v1")]).status).toBe("OPEN");
  expect(verify(key, [check("v2", "v2", ["web"])]).status).toBe("OPEN");
  expect(verify(key, [check("v1", "v2")]).status).toBe("VERIFIED FIXED");
});

test.each([
  ["config", "history", 1, "VERIFIED FIXED"],
  ["history", "config", 1, "VERIFIED FIXED"],
  ["config", "history", 2, "OPEN"],
  ["history", "config", 2, "OPEN"],
] as const)("compare %s with %s across an outage for %i components", (before, after, n, status) => {
  const components = ["web", "api"].slice(0, n);
  function source(name: string, revision: string, at: number) {
    return name === "config"
      ? {
          components,
          revision,
          revision_source: "config" as const,
          build: "dokimos-1",
          run_started_ms: at,
          deployment: undefined,
          configured_revision: revision,
          unrecorded: components,
        }
      : {
          components,
          revision,
          revision_source: "history" as const,
          deployment: { ...rollout(revision, revision, components), observed_ms: at },
        };
  }
  const { finding_id: key } = record(makeProof("first", source(before, "v1", 1)));
  expect(verify(key, [correction(key, "changed", source(after, "v2", 9))]).status).toBe(status);
});

test.each([
  [-1, 0],
  [0, 0],
  [101, 0],
  [1.5, 0],
  [1, -1],
  [1, Infinity],
])("reject out-of-range Finding pages (%i, %i)", (limit, offset) => {
  const { finding_id: key } = record(makeProof("first"));
  for (const load of [
    () => findings.listFindings(store, limit, offset),
    () => findings.openFindingsForPage(store, "/items", limit, offset),
    () => findings.searchFindings(store, "save", limit, offset),
    () => findings.findingDetail(store, key, read, { limit, offset }),
  ])
    expect(load).toThrow(/page size/);
});

test("do not combine different deployments of a secondary component to claim one fix", () => {
  const scope = { components: ["web", "api"], fix_components: ["api"], revision: "v1" };
  const old = { ...scope, deployment: { ...rollout("v1", "v1"), observed_ms: 1 } };
  const { finding_id: key } = record(makeProof("first", old));
  record(makeProof("other", { ...old, finding: key, record: "row2" }));
  const both = [
    correction(key, "one", { ...scope, deployment: rollout("v1", "v2") }),
    correction(key, "two", { ...scope, deployment: rollout("v1", "v3"), record: "row2" }),
  ];
  expect(verify(key, both).status).toBe("OPEN");
});
