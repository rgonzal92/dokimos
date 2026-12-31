import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import * as v from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { outcome } from "../src/core/models.ts";
import { render } from "../src/core/report/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { invalidateFact, invalidateFactsByFiles, queryFacts, saveFact } from "../src/store/facts.ts";
import { evaluateRun, prepareBatch, record, startRun } from "../src/store/report.ts";
import { lookupMap } from "../src/surface/map-lookup.ts";

const png = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGJiYGAAAAAA///5C/FYAAAABklEQVQDAAAMAAMmccOwAAAAAElFTkSuQmCC",
  "base64",
);
const cleanCounts = {
  console: 0,
  page: 0,
  http: 0,
  graphql_checked: 0,
  graphql_errors: 0,
  graphql_incomplete: 0,
};

function makeGraph(files: Record<string, string>) {
  const base = mkdtempSync(join(tmpdir(), "phase6-map-"));
  const web = join(base, "web");
  for (const [name, content] of Object.entries(files)) {
    mkdirSync(dirname(join(web, name)), { recursive: true });
    writeFileSync(join(web, name), content);
  }
  const map = join(base, "map.db");
  const ledger = join(base, "ledger.db");
  const sync = () => syncMap(map, [{ id: "web", root: web, role: "frontend" }]);
  const first = sync();
  onTestFinished(() => rmSync(base, { recursive: true, force: true }));
  return { base, web, map, ledger, sync, first };
}

test("mapper reports exact omitted counts for >=5-consumer shared deps and >10-caller helpers while keeping shared-state pages discoverable", () => {
  const peers = Array.from({ length: 5 }, (_, i) => i);
  const helpers = Array.from({ length: 12 }, (_, i) => i);
  const files: Record<string, string> = {
    "shared.tsx": `export function SharedBadge(){return <span>Badge</span>}`,
    "format.ts": `export function coreFmt(){return 1}\nexport function fmt(){return coreFmt()}`,
    "state.ts": `export function readQueueState(){return localStorage.getItem("priority_mode")}`,
    "primary.tsx": `import {SharedBadge} from "./shared";
      export function Primary(){localStorage.setItem("priority_mode","urgent");return <SharedBadge/>}`,
    "queue.tsx": `import {readQueueState} from "./state";
      export function Queue(){const m=readQueueState();return <div>{m}</div>}`,
    "routes.tsx": `
      import {Primary} from "./primary";
      import {Queue} from "./queue";
      ${peers.map((i) => `import {Peer${i}} from "./Peer${i}";`).join("\n")}
      ${helpers.map((i) => `import {H${i}} from "./H${i}";`).join("\n")}
      export const routes=[
        {path:"/primary",Component:Primary},
        {path:"/queue",Component:Queue},
        ${peers.map((i) => `{path:"/peer${i}",Component:Peer${i}}`).join(",")},
        ${helpers.map((i) => `{path:"/h${i}",Component:H${i}}`).join(",")},
      ];`,
  };
  for (const i of peers)
    files[`Peer${i}.tsx`] =
      `import {SharedBadge} from "./shared"; export function Peer${i}(){return <SharedBadge/>}`;
  for (const i of helpers)
    files[`H${i}.tsx`] = `import {fmt} from "./format"; export function H${i}(){return <b>{fmt()}</b>}`;

  const { map, ledger } = makeGraph(files);

  const primaryImpact = lookupMap(map, ledger, { mode: "impact", target: "/primary" });
  expect(primaryImpact).toContain("/peer4");
  expect(primaryImpact).toContain("/primary");

  const directBadge = lookupMap(map, ledger, { mode: "impact", target: "SharedBadge", top: 20 });
  for (const route of ["/primary", "/peer0", "/peer1", "/peer2", "/peer3", "/peer4"])
    expect(directBadge).toContain(route);

  const sharedStateOnly = lookupMap(map, ledger, { mode: "impact", target: "readQueueState" });
  expect(sharedStateOnly).toContain("/queue");

  const helperStop = lookupMap(map, ledger, { mode: "impact", target: "coreFmt" });
  expect(helperStop).toContain("affected Pages not shown (2)");
  const directHelper = lookupMap(map, ledger, { mode: "impact", target: "fmt", top: 20 });
  expect(directHelper).toContain("/h0");
  expect(directHelper).toContain("/h11");
});

test("shared-component Playwright selectors surface under candidate_tests in page dossiers without polluting exact tests", () => {
  const { map, ledger } = makeGraph({
    "routes.tsx": `import {NewTicket} from "./NewTicket"; import {RuleEditor} from "./RuleEditor";
      export const routes=[{path:"/tickets/new",Component:NewTicket},{path:"/rules",Component:RuleEditor}];`,
    "NewTicket.tsx": `export function NewTicket(){return <button data-testid="priority-select">Critical</button>}`,
    "RuleEditor.tsx": `export function RuleEditor(){return <button data-testid="priority-select">Urgent</button>}`,
    "priority.spec.ts": `test("shared dropdown check", async ({page}) => { await open(page); await page.getByTestId("priority-select").click(); });`,
  });
  const reply = lookupMap(map, ledger, { mode: "context", target: "/tickets/new", details: true });
  const dossier = JSON.parse(reply.split("\n")[1] ?? "");
  const page = dossier.pages[0];
  expect(page.tests).toEqual([]);
  expect(page.candidate_tests).toEqual([
    expect.objectContaining({
      title: "shared dropdown check",
      link: "shared selector candidate",
    }),
  ]);
});

test("app_facts stores scoped masked facts and auto-invalidates when source files change on map sync", () => {
  const { web, ledger, sync, first } = makeGraph({
    "Select.tsx": `export function Select(){return <select data-testid="prio"><option>Critical</option></select>}`,
    "Other.tsx": `export function Other(){return <div>Unchanged</div>}`,
    "routes.tsx": `import {Select} from "./Select"; import {Other} from "./Other";
      export const routes=[{path:"/tickets/new",Component:Select},{path:"/other",Component:Other}];`,
  });
  const db = connectLedger(ledger);
  onTestFinished(() => {
    db.close();
  });

  const selectHash = first.fileHashes.get("web:Select.tsx") ?? "";
  const otherHash = first.fileHashes.get("web:Other.tsx") ?? "";
  expect(selectHash).toMatch(/^[0-9a-f]{64}$/);

  const secret = ["Bearer ", "eyJ", "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"].join("");
  const f1 = saveFact(db, {
    route_scope: "/tickets/new",
    role: "SupportAgent",
    build: "2.14.0",
    environment: "https://staging.example.test",
    source_ref: "web:Select.tsx:1",
    file_hash: selectHash,
    summary: `Priority dropdown renders Critical (${secret})`,
    verified_ms: 1000,
  });
  const f2 = saveFact(db, {
    route_scope: "/other",
    role: "",
    build: "2.14.0",
    environment: "https://staging.example.test",
    source_ref: "web:Other.tsx",
    file_hash: otherHash,
    summary: "Other page static header verified",
    verified_ms: 1000,
  });

  const active = queryFacts(db, { route_scope: "/tickets/new", role: "SupportAgent" });
  expect(active.truncated).toBe(false);
  expect(active.facts).toHaveLength(1);
  expect(active.facts[0]?.summary).toContain("[masked]");
  expect(active.facts[0]?.summary).not.toContain("hbGciOiJIUzI1NiJ9");

  writeFileSync(
    join(web, "Select.tsx"),
    `export function Select(){return <select data-testid="prio"><option>Urgent</option></select>}`,
  );
  expect(queryFacts(db, { route_scope: "/tickets/new" }).facts).toHaveLength(1);
  const next = sync();
  const invalidated = invalidateFactsByFiles(db, next.fileHashes);
  expect(invalidated).toBe(1);
  expect(queryFacts(db, { route_scope: "/tickets/new" }).facts).toEqual([]);
  expect(queryFacts(db, { route_scope: "/tickets/new", includeStale: true }).facts[0]).toMatchObject({
    fact_id: f1,
    stale: 1,
  });
  expect(queryFacts(db, { route_scope: "/other" }).facts).toHaveLength(1);

  expect(invalidateFact(db, f2)).toBe(1);
  expect(queryFacts(db, { route_scope: "/other" }).facts).toEqual([]);
});

test("invalidates app facts beyond the first 5000 rows", () => {
  const root = mkdtempSync(join(tmpdir(), "facts-scan-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  const db = connectLedger(join(root, "ledger.db"));
  try {
    db.exec(`WITH RECURSIVE ids(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM ids WHERE n < 5001)
      INSERT INTO app_facts (fact_id, route_scope, role, build, environment, source_ref, file_hash, summary, verified_ms)
      SELECT CAST(n AS TEXT), '/tickets', '', '', '', 'web:Select.tsx', 'old', 'Observed menu', 1 FROM ids`);
    expect(invalidateFactsByFiles(db, new Map([["web:Select.tsx", "updated"]]))).toBe(5001);
    expect(queryFacts(db).facts).toEqual([]);
  } finally {
    db.close();
  }
});

test("recovering on attempt 2 preserves attempt 1 failure evidence in both report.md and jira-comment.md", () => {
  const root = mkdtempSync(join(tmpdir(), "phase6-recov-"));
  const data = join(root, ".dokimos");
  mkdirSync(data, { mode: 0o700 });
  writeFileSync(
    join(data, "config.toml"),
    '[app]\nbase_url="https://staging.example.test"\nrevision="r-600"\n',
    {
      mode: 0o600,
    },
  );
  const db = connectLedger(join(data, "ledger.db"));
  onTestFinished(() => {
    db.close();
    rmSync(root, { recursive: true, force: true });
  });

  const c1 = {
    id: "C1",
    intent: "VERIFY FIX",
    criteria: ["Dropdown displays Critical"],
    pages: ["/tickets/new"],
    prerequisites: ["SupportAgent"],
  };
  startRun(
    db,
    "recov-run",
    {
      kind: "start",
      command: "test",
      ticket: "REC-6",
      criteria: c1.criteria,
      pages: c1.pages,
      cases: [c1],
      selected: ["C1"],
    },
    root,
  );
  const append = (entry: unknown) => record(db, "recov-run", entry, { workspace: root });
  const shot = (name: string) => {
    const rel = `.dokimos/runs/recov-run/${name}.png`;
    mkdirSync(join(root, ".dokimos/runs/recov-run"), { recursive: true, mode: 0o700 });
    writeFileSync(join(root, rel), png, { mode: 0o600 });
    return rel;
  };
  const makeObs = (path: string) => {
    const parsed = v.parse(outcome, {
      result: {
        ok: true,
        steps_completed: 1,
        current_url: "https://staging.example.test/tickets/new",
        matched_route: "/tickets/new",
        evidence: cleanCounts,
        screenshot_path: path,
      },
    }).result;
    if (!parsed) throw new Error("Missing result.");
    return parsed;
  };

  const correction = {
    deployment_fix: "dropdown",
    deployment: {
      source: "user",
      component: "web",
      revision: "r-600",
      observed_ms: Date.now(),
      environment: "https://staging.example.test",
      correction: "dropdown",
    },
  };
  const b1 = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 1,
      rule: "Current",
      note: "Initial attempt with stale locator",
      ...correction,
      expected: "Dropdown displays Critical",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 1, revision: "r-600", record: "rec1" },
  ]).batch;
  const p1 = prepareBatch(db, root, b1);
  p1.claim(["check"]);
  const shot1 = shot("attempt1-mismatch");
  p1.observe(makeObs(shot1));
  append({
    kind: "assessment",
    case: "C1",
    attempt: 1,
    batch: b1,
    actual: "Cached locator mismatched renamed label",
    conclusion: "uncertain",
    decisive: false,
    viewed: true,
  });

  const b2 = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 2,
      rule: "Current",
      note: "Recovered with fresh Snapshot Ref matching Critical",
      ...correction,
      expected: "Dropdown displays Critical",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 2, revision: "r-600", record: "rec1" },
  ]).batch;
  const p2 = prepareBatch(db, root, b2);
  p2.claim(["check"]);
  p2.observe(makeObs(shot("attempt2-fixed")));
  append({
    kind: "assessment",
    case: "C1",
    attempt: 2,
    batch: b2,
    actual: "Dropdown displays Critical",
    conclusion: "match",
    decisive: true,
    viewed: true,
  });

  const rendered = render("recov-run", evaluateRun(db, "recov-run", root));
  expect(rendered.summary.verdict).toBe("PASS");
  expect(rendered.summary.counts).toMatchObject({ total: 1, passed: 1, attempts: 2 });
  expect(rendered.text).toContain(
    `Prior failure evidence preserved: Attempt 1 (uncertain, evidence \`${shot1}\`)`,
  );
  expect(rendered.jiraComment).toContain(
    `Prior failure evidence preserved: Attempt 1 (uncertain, evidence \`${shot1}\`)`,
  );
});
