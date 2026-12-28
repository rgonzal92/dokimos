import { randomUUID } from "node:crypto";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import type { Database } from "better-sqlite3";
import * as v from "valibot";
import { codeSymbol, type Locator, locator } from "../../core/models.ts";
import { connectMap, snapshot, write } from "../db.ts";
import { ensurePage, refreshPages, replaceSourceSeeds } from "../navigation.ts";
import { EXTRACTION_REVISION, type Graph, type Scan, type Summary, type Warning } from "./types.ts";

const text = v.string();
const list = v.array(text);
const destinations = v.array(v.tuple([text, text]));
const summary = v.object({
  symbols: v.array(codeSymbol),
  dependencies: text,
  notes: v.optional(list),
  specs: v.optional(
    v.array(
      v.object({
        repo: text,
        path: text,
        title: text,
        line: v.number(),
        assertions: list,
        lines: v.optional(v.array(v.number())),
        visits: destinations,
        clicks: destinations,
        controls: v.array(v.tuple([text, locator])),
      }),
    ),
  ),
});
function meta(db: Database, key: string) {
  return db.prepare<[string], string>("SELECT value FROM meta WHERE key=?").pluck().get(key);
}
type Saved = { repo_id: string; rel_path: string; blake3_hash: string; module_json: string };
function summaries(db: Database) {
  const saved = new Map<string, { hash: string; summary: Summary }>();
  const rows = db.prepare<[], Saved>("SELECT repo_id, rel_path, blake3_hash, module_json FROM indexed_files");
  for (const row of rows.iterate()) {
    try {
      const parsed = v.safeParse(summary, JSON.parse(row.module_json));
      if (parsed.success)
        saved.set(`${row.repo_id}/${row.rel_path}`, { hash: row.blake3_hash, summary: parsed.output });
    } catch {
      /* An unreadable cache entry requires fresh extraction. */
    }
  }
  return saved;
}

export function previous(path: string, full: boolean) {
  const db = connectMap(path);
  try {
    return db
      .transaction(() => {
        const reusable = !full && meta(db, "extraction_revision") === String(EXTRACTION_REVISION);
        const tracked = v.parse(list, JSON.parse(meta(db, "git_sources") ?? "[]"));
        return {
          stamp: meta(db, "refresh"),
          tracked: new Set(tracked),
          saved: reusable ? summaries(db) : new Map<string, { hash: string; summary: Summary }>(),
        };
      })
      .deferred();
  } finally {
    db.close();
  }
}

type FileIds = Map<string, number>;
const fileKey = (repo: string, path: string) => `${repo}:${path}`;
function saveRepos(db: Database, scans: Scan[], now: number) {
  db.exec("DELETE FROM repos");
  const save = db.prepare("INSERT INTO repos VALUES(?,?,?,?,?)");
  const file = db.prepare(
    "INSERT INTO indexed_files(repo_id,rel_path,blake3_hash,lang,last_synced_ms,module_json) VALUES(?,?,?,?,?,?)",
  );
  const ids: FileIds = new Map();
  for (const { repo, head, files, missing } of scans) {
    save.run(repo.id, repo.root, repo.role, head, missing ? null : now);
    for (const f of files) {
      const { lastInsertRowid } = file.run(repo.id, f.path, f.hash, f.lang, now, JSON.stringify(f.summary));
      ids.set(fileKey(repo.id, f.path), Number(lastInsertRowid));
    }
  }
  return ids;
}

function saveWarnings(db: Database, warnings: Warning[], files: FileIds) {
  const save = db.prepare(
    `INSERT INTO unresolved_refs(repo_id,file_id,src_node_id,rel_path,line,target_symbol,expected_kind,reason)
    VALUES(?,?,?,?,?,?,?,?)`,
  );
  for (const { repo, path, line, reason, target = null, kind = null, node } of warnings) {
    const file = files.get(fileKey(repo, path)) ?? null;
    save.run(repo, file, node === undefined ? null : node + 1, path, line, target, kind, reason);
  }
}

function saveGraph(db: Database, graph: Graph, files: FileIds) {
  const node = db.prepare("INSERT INTO code_nodes VALUES(?,?,?,?,?,?,?)");
  const edge = db.prepare("INSERT OR IGNORE INTO code_edges VALUES(?,?,?)");
  const rule = db.prepare(
    "INSERT OR IGNORE INTO schema_constraints(node_id,field,rule,value) VALUES(?,?,?,?)",
  );
  const page = db.prepare("INSERT INTO page_nodes VALUES(?,?)");
  for (const [index, { repo, path, symbol: s }] of graph.nodes.entries()) {
    const id = index + 1;
    const terms = [
      path,
      s.kind,
      s.name,
      ...s.aliases,
      ...s.rules.flat(),
      ...s.refs.map(([, name]) => name),
      ...s.effects.map((e) => e.subject),
    ];
    node.run(id, files.get(fileKey(repo, path)), s.kind, s.name, terms.join(" "), s.line, JSON.stringify(s));
    for (const item of s.rules) rule.run(id, ...item);
    if (s.kind === "route") page.run(ensurePage(db, s.name), id);
  }
  for (const [from, to, kind] of graph.edges) edge.run(from + 1, to + 1, kind);
}
function reconcile(db: Database, graph: Graph, now: number, cited: string[] | undefined) {
  const frames = new Map<number, string>(),
    samples = new Map<string, number>();
  const tests = new Map<number, [string, string, number, string, string, string][]>();
  const pageObjects = new Map<number, string[]>();
  const controls: (Locator & { owner?: number; handler?: string })[] = [];
  const churn = db.prepare("UPDATE pages SET churn_30d=? WHERE page_id=?");
  db.exec("UPDATE pages SET churn_30d=0 WHERE churn_30d<>0");
  for (const [route, seeds] of graph.seeds) {
    const page = ensurePage(db, route);
    churn.run(seeds.churn, page);
    if (seeds.frame) frames.set(page, seeds.frame);
    for (const sample of seeds.samples) samples.set(sample, page);
    if (seeds.pageObjects) pageObjects.set(page, [...seeds.pageObjects].sort());
    if (seeds.tests.length)
      tests.set(
        page,
        seeds.tests.map((t) => [
          t.path,
          t.title,
          t.line,
          t.assertions.join(" | "),
          t.repo,
          JSON.stringify(t.lines ?? []),
        ]),
      );
    for (const { control, handler, owner } of seeds.controls.values())
      controls.push({
        ...control,
        page_id: page,
        frame_chain: control.frame_chain || seeds.frame,
        ...(owner === undefined ? {} : { owner: owner + 1 }),
        ...(handler ? { handler } : {}),
      });
  }
  const components = graph.nodes.flatMap(({ symbol }, i) =>
    symbol.controls.map(([control]) => ({ owner: i + 1, control })),
  );
  const seeded = replaceSourceSeeds(db, { frames, samples, controls, components, tests, pageObjects }, now);
  if (cited) refreshPages(db, cited);
  return seeded;
}

export function citations(path: string) {
  const ledger = join(dirname(path), "ledger.db");
  const paths = new Map<string, Set<string>>();
  if (!existsSync(ledger)) return paths;
  const result = snapshot(
    ledger,
    "SELECT DISTINCT repo_id,rel_path FROM evidence_declarations WHERE rel_path LIKE '%.md' LIMIT 257",
  );
  if (!result.rows || result.rows.length > 256)
    throw new Error("Could not verify the cited source files. Retry map sync.");
  for (const { repo_id, rel_path } of result.rows) {
    if (typeof repo_id !== "string" || typeof rel_path !== "string")
      throw new Error("Invalid source citation");
    const selected = paths.get(repo_id) ?? new Set();
    selected.add(rel_path);
    paths.set(repo_id, selected);
  }
  return paths;
}
function citedPages(path: string) {
  const ledger = join(dirname(path), "ledger.db");
  if (!existsSync(ledger)) return [];
  const result = snapshot(ledger, "SELECT DISTINCT route FROM finding_pages");
  return result.rows?.map((r) => String(r.route));
}

type Update = { scans: Scan[]; graph: Graph; generation: string; stamp: string | undefined; now: number };
function saveMeta(db: Database, { scans, generation, now }: Update) {
  const put = db.prepare("INSERT OR REPLACE INTO meta VALUES (?,?)");
  put.run("sources", JSON.stringify(scans.map((s) => s.repo.id)));
  put.run("git_sources", JSON.stringify(scans.filter((s) => s.tracked).map((s) => s.repo.id)));
  put.run("generation", generation);
  put.run("extraction_revision", String(EXTRACTION_REVISION));
  put.run("saved_ms", String(now));
  put.run("refresh", randomUUID());
}

export function publish(path: string, update: Update, validate: () => Warning[]) {
  const { stamp, scans, graph, now } = update;
  const cited = citedPages(path);
  const db = connectMap(path);
  try {
    return write(db, () => {
      if (stamp !== meta(db, "refresh")) throw new Error("Another refresh saved a newer Source Map.");
      const files = saveRepos(db, scans, now);
      saveGraph(db, graph, files);
      const seeded = reconcile(db, graph, now, cited);
      saveMeta(db, update);
      const changed = validate();
      saveWarnings(db, [...graph.warnings, ...changed], files);
      return { seeded, changed };
    });
  } finally {
    db.close();
  }
}
