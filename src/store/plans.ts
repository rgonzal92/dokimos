import { hash } from "node:crypto";
import { join, resolve } from "node:path";
import type { Database } from "better-sqlite3";
import { loadConfig } from "../core/config.ts";
import { pageRoute } from "../core/endpoints.ts";
import { readRegular } from "../core/files.ts";
import type { Citation } from "../core/plan/index.ts";
import { checked, type Plan } from "../core/plan/index.ts";
import { openDatabase, verifiedSnapshot } from "./_open.ts";
import { ledgerSchema } from "./_schema.ts";
import { write } from "./db.ts";
import { existingTests } from "./navigation.ts";

export function savedPlan(path: string, id: string) {
  try {
    const db = verifiedSnapshot(path, ledgerSchema);
    try {
      return findPlan(db, id);
    } finally {
      db.close();
    }
  } catch {
    throw new Error("Stop. Could not verify the saved ledger and plan. Check storage and setup.");
  }
}
export function listPlans(db: Database) {
  return db
    .prepare<[], string>("SELECT plan_id FROM plans ORDER BY seeded_ms DESC,plan_id LIMIT 5")
    .pluck()
    .all();
}
const storedDetails = new WeakMap<Plan, string>();
function findPlan(db: Database, id: string) {
  const row = db.prepare<[string], string>("SELECT details FROM plans WHERE plan_id=?").pluck().get(id);
  if (row === undefined) return;
  const plan = checked(JSON.parse(row));
  if (plan.plan_id !== id) throw new Error("Check the saved plan ID.");
  storedDetails.set(plan, row);
  return plan;
}
export function readPlan(db: Database, id: string) {
  const plan = findPlan(db, id);
  if (!plan) throw new Error("Unknown plan. Check the saved plan name.");
  return plan;
}
export class DuplicatePlan extends Error {}
export function savePlan(db: Database, plan: Plan, previous?: Plan) {
  const id = plan.plan_id;
  const raw = JSON.stringify(checked(plan));
  if (Buffer.byteLength(raw) > 8388608) throw new Error("Shorten the saved plan.");
  write(db, () => {
    if (!previous) {
      const inserted = db
        .prepare("INSERT INTO plans VALUES (?,?,?,?) ON CONFLICT(plan_id) DO NOTHING")
        .run(id, plan.created_ms, plan.generation, raw);
      if (!inserted.changes) throw new DuplicatePlan("Duplicate plan ID.");
    } else {
      const count = db
        .prepare("UPDATE plans SET details=? WHERE plan_id=? AND details=?")
        .run(raw, id, storedDetails.get(previous) ?? JSON.stringify(previous));
      if (!count.changes) throw new Error("The plan changed. Read it again.");
      db.prepare("DELETE FROM plan_obligations WHERE plan_id=?").run(id);
      db.prepare("DELETE FROM plan_cases WHERE plan_id=?").run(id);
      db.prepare("DELETE FROM plan_gaps WHERE plan_id=?").run(id);
    }
    const obligation = db.prepare("INSERT INTO plan_obligations VALUES(?,?,?,?,?)");
    const add = db.prepare("INSERT INTO plan_cases VALUES(?,?,?,?)");
    const gap = db.prepare("INSERT INTO plan_gaps VALUES(?,?,?,?)");
    for (const o of plan.obligations) obligation.run(id, o.id, o.disposition, o.digest, JSON.stringify(o));
    for (const c of plan.cases) add.run(id, c.id, c.status, JSON.stringify(c));
    for (const [i, g] of plan.gaps.entries()) gap.run(id, i, g.text, g.advisory);
  });
}
export function linkPlan(db: Database, plan: Plan, run: string, link: string, selection: string[]) {
  if (!/^[0-9a-f]{32}$/.test(link)) throw new Error("Invalid run link.");
  db.prepare("INSERT INTO plan_runs VALUES (?,?,?,?)").run(
    link,
    plan.plan_id,
    run,
    JSON.stringify(selection),
  );
}

function asserted(db: Database, c: Citation) {
  const key = c.page.split(":/")[0];
  const id = db
    .prepare<
      [string, string],
      number
    >(`SELECT page_id FROM pages JOIN page_nodes USING(page_id) JOIN code_nodes USING(node_id) JOIN indexed_files USING(file_id)
 WHERE route_pattern=? AND repo_id=?`)
    .pluck()
    .get(pageRoute(c.page), key ?? "");
  if (!id) return false;
  return existingTests(db, id, 10_000).some(({ repo, path, line, checks }) => {
    if (c.file !== `${repo}:${path}` || c.declaration !== line) return false;
    if (!c.line) return !c.check;
    if (!c.check || /…|withheld/.test(c.check)) return false;
    return checks.some(([at, text]) => at === c.line && text === c.check);
  });
}
function current(workspace: string, db: Database, c: Citation) {
  const [repo, path, ...extra] = c.file.split(":");
  if (!repo || !path || extra.length || !/^(?:[\w.-]+\/)*[\w.-]+\.[mc]?[tj]sx?$/.test(path)) return "";
  const root = loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true }).repos.find(
    (r) => r.id === repo,
  )?.root;
  const row = db
    .prepare<[string, string], { root: string; digest: string }>(
      "SELECT root,blake3_hash digest FROM indexed_files JOIN repos USING(repo_id) WHERE repo_id=? AND rel_path=?",
    )
    .get(repo, path);
  if (!root || !row || resolve(workspace, root) !== row.root) return "";
  const file = readRegular(join(row.root, path), { limit: 2_000_000, private: false });
  return hash("sha256", file) === row.digest ? row.digest : "";
}
export function citations(workspace: string) {
  const seen = new Map<string, string>();
  return (c: Citation) => {
    try {
      const db = openDatabase(join(workspace, ".dokimos/map.db"), true);
      try {
        if (!seen.has(c.file) && seen.size < 20) seen.set(c.file, current(workspace, db, c));
        const hash = seen.get(c.file);
        return !!hash && (c.revision === hash || c.revision === hash.slice(0, 16)) && asserted(db, c);
      } finally {
        db.close();
      }
    } catch {
      return false;
    }
  };
}
