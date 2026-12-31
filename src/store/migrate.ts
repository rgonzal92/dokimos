import { hash } from "node:crypto";
import { lstatSync, readdirSync } from "node:fs";
import { join } from "node:path";
import type { Database } from "better-sqlite3";
import { knownId } from "../core/config.ts";
import { ACTIVE_RUN_PREFIX, MAX_RUN, readRegular } from "../core/files.ts";

import { checked } from "../core/plan/index.ts";
import { privateFolder } from "../core/private.ts";
import { fromState, requireValid, restoreNavigation } from "./_legacy.ts";
import { verifiedSnapshot } from "./_open.ts";
import { ledgerSchema, mapSchema } from "./_schema.ts";
import { connectMap, runLedger, write } from "./db.ts";
import { linkPlan, savePlan } from "./plans.ts";
import * as reports from "./report.ts";

function legacyFiles(folder: string) {
  if (!lstatSync(folder, { throwIfNoEntry: false })) return [];
  privateFolder(folder);
  return readdirSync(folder).sort();
}
function receipts(ledger: Database) {
  const record = ledger.prepare("INSERT INTO legacy_imports VALUES(?,?,?)");
  return (file: string, bytes: Buffer, count: number) => record.run(file, hash("sha256", bytes), count);
}
function plans(ledger: Database, dir: string) {
  const receipt = receipts(ledger);
  const base = join(dir, "plans");
  const links = new Map<string, string>();
  for (const name of legacyFiles(base)) {
    requireValid(!/^\.dokimos-(save|pending|staging)/.test(name));
    if (!name.endsWith(".plan.json")) continue;
    const raw = readRegular(join(base, name), { limit: 8388608 });
    const plan = checked(JSON.parse(new TextDecoder("utf8", { fatal: true }).decode(raw)));
    requireValid(name === `${plan.plan_id}.plan.json`);
    savePlan(ledger, plan);
    for (const [i, run] of plan.run_ids.entries()) {
      const link = plan.run_links[i];
      requireValid(knownId(run) && !links.has(run));
      if (link === "") continue;
      requireValid(link);
      linkPlan(ledger, plan, run, link);
      links.set(run, link);
    }
    receipt(`plans/${name}`, raw, plan.cases.length);
  }
  return links;
}
function journal(run: string, data: Buffer) {
  const lines = new TextDecoder("utf8", { fatal: true }).decode(data).split("\n");
  requireValid(lines.pop() === "" && lines.length > 0);
  const events: unknown[] = [];
  for (const line of lines) {
    requireValid(Buffer.byteLength(line) <= 65536);
    const pair = JSON.parse(line);
    requireValid(
      Array.isArray(pair) && pair.length === 2 && pair[0] === run && JSON.stringify(pair) === line,
    );
    const records = Array.isArray(pair[1]) ? pair[1] : [pair[1]];
    requireValid(records.length > 0);
    events.push(...records);
  }
  return events;
}
function runs(ledger: Database, dir: string, links: Map<string, string>) {
  const receipt = receipts(ledger);
  const empty = ledger.prepare("INSERT INTO runs VALUES(?,0,NULL)");
  const finish = ledger.prepare("INSERT INTO run_events VALUES(?,1,?)");
  const base = join(dir, "runs"),
    files = legacyFiles(base);
  const active = new Set(
    files.filter((f) => f.startsWith(ACTIVE_RUN_PREFIX)).map((f) => f.slice(ACTIVE_RUN_PREFIX.length)),
  );
  for (const run of files) {
    if (!knownId(run)) continue;
    const folder = join(base, run);
    if (!lstatSync(folder).isDirectory()) {
      requireValid(!lstatSync(folder).isSymbolicLink());
      continue;
    }
    const file = join(folder, "report.jsonl");
    if (!lstatSync(file, { throwIfNoEntry: false })) continue;
    privateFolder(folder);
    const raw = readRegular(file, { limit: MAX_RUN });
    if (!raw.length) {
      empty.run(run);
      finish.run(run, JSON.stringify({ kind: "finish", imported: true }));
      receipt(`runs/${run}`, raw, 0);
      active.delete(run);
      continue;
    }
    const events = journal(run, raw);
    const link = links.get(run);
    requireValid(((events[0] as { plan_link?: string }).plan_link ?? "") === (link ?? ""));
    reports.importRun(ledger, run, events, link, active.has(run));
    receipt(`runs/${run}`, raw, events.length);
    active.delete(run);
  }
  requireValid(!active.size);
}
function upgrade(ledger: Database, dir: string, checkpoint: () => void) {
  const has = (source: string) => ledger.prepare("SELECT 1 FROM legacy_imports WHERE source=?").get(source);
  if (!has("ledger_imported"))
    write(ledger, () => {
      if (has("complete")) {
        ledger.exec("UPDATE legacy_imports SET source='ledger_imported' WHERE source='complete'");
        return;
      }
      fromState(ledger, dir);
      runs(ledger, dir, plans(ledger, dir));
      receipts(ledger)("ledger_imported", Buffer.from("legacy-v1"), 1);
    });
  checkpoint();
  if (has("state.db")) {
    const map = connectMap(join(dir, "map.db"));
    try {
      restoreNavigation(ledger, map);
    } finally {
      map.close();
    }
  }
  if (!has("complete")) receipts(ledger)("complete", Buffer.from("legacy-v1"), 1);
}
function hasOriginals(dir: string) {
  return (
    lstatSync(join(dir, "state.db"), { throwIfNoEntry: false }) ||
    legacyFiles(join(dir, "plans")).some(
      (f) => f.endsWith(".plan.json") || /^\.dokimos-(save|pending|staging)/.test(f),
    ) ||
    legacyFiles(join(dir, "runs")).some((f) => {
      if (f.startsWith(ACTIVE_RUN_PREFIX)) return true;
      if (!knownId(f)) return false;
      const folder = join(dir, "runs", f);
      const stat = lstatSync(folder);
      requireValid(!stat.isSymbolicLink());
      return stat.isDirectory() && lstatSync(join(folder, "report.jsonl"), { throwIfNoEntry: false });
    })
  );
}
export function migrate(workspace: string, checkpoint = () => {}) {
  const dir = join(workspace, ".dokimos");
  if (!lstatSync(dir, { throwIfNoEntry: false })) return [];
  privateFolder(dir);
  if (!lstatSync(join(dir, "ledger.db"), { throwIfNoEntry: false }) && !hasOriginals(dir)) return [];
  const { db, close } = runLedger(workspace, true);
  try {
    upgrade(db, dir, checkpoint);
    return reports.sealedRuns(db);
  } finally {
    close();
  }
}
export function requireUpgrade(workspace: string) {
  const dir = join(workspace, ".dokimos");
  const old = hasOriginals(dir);
  const path = join(dir, "ledger.db");
  const pending = new Error("Run setup to import prior records. Preserve the originals.");
  if (!lstatSync(path, { throwIfNoEntry: false })) {
    if (old) throw pending;
    return;
  }
  const ledger = verifiedSnapshot(path, ledgerSchema);
  try {
    const has = (source: string) => ledger.prepare("SELECT 1 FROM legacy_imports WHERE source=?").get(source);
    if (!old && !ledger.prepare("SELECT 1 FROM legacy_imports LIMIT 1").get()) return;
    if (!has("ledger_imported") || !has("complete")) throw pending;
    if (!has("state.db")) return;
  } finally {
    ledger.close();
  }
  const file = join(dir, "map.db");
  if (!lstatSync(file, { throwIfNoEntry: false })) throw pending;
  const map = verifiedSnapshot(file, mapSchema);
  try {
    if (!map.prepare("SELECT 1 FROM meta WHERE key='imported_navigation'").get()) throw pending;
  } finally {
    map.close();
  }
}
