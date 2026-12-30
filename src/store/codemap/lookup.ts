import type { Database } from "better-sqlite3";
import * as v from "valibot";
import { matches } from "../../core/endpoints.ts";
import { codeSymbol } from "../../core/models.ts";
import { shown } from "../../core/sanitize.ts";
import { reusableIntent } from "../_bounds.ts";
import { MissingDatabase, verifiedSnapshot } from "../_open.ts";
import { ledgerSchema, mapSchema } from "../_schema.ts";
import { queryFacts } from "../facts.ts";
import { existingTests, mappedRoute, pageHints, pageMemories } from "../navigation.ts";
import { claims } from "./lookup-grants.ts";
import { findings } from "./lookup-ledger.ts";
import { type CodeSymbol, EXTRACTION_REVISION, pageLimits, type Warning } from "./types.ts";

type Row = {
  id: number;
  repo: string;
  path: string;
  kind: string;
  name: string;
  line: number;
  attrs: string | null;
};
export type Node = Omit<Row, "attrs"> & { readonly item: CodeSymbol };
export type Page = { id: number; route: string; churn: number; frame: string };
export type Edge = { src: number; dst: number; kind: string };
const selectNodes = `SELECT node_id id,repo_id repo,rel_path path,kind,name,coalesce(line,1) line,attrs
  FROM code_nodes JOIN indexed_files USING(file_id)`;

const selectWarnings =
  "SELECT repo_id repo,rel_path path,line,reason,target_symbol target FROM unresolved_refs";

function decode({ attrs, ...row }: Row): Node {
  let item: CodeSymbol | undefined;
  return {
    ...row,
    get item() {
      const { kind, name, line } = row;
      item ??= v.parse(codeSymbol, { ...JSON.parse(attrs || "{}"), kind, name, line });
      return item;
    },
  };
}

export type Control = {
  owner: number;
  intent: string;
  strategy: string;
  value: string;
  name: string | null;
  role: string | null;
  source: number;
};
const hubs = `SELECT e.dst FROM code_nodes n CROSS JOIN code_edges e ON e.dst=n.node_id
  WHERE n.kind='function' AND e.kind IN ('call','event')`;
export type Upstream = { ids: number[]; edges: Edge[]; stopped: { id: number; callers: number }[] };
const traced = "e.kind NOT IN ('tentative','import','unresolved','alias')";
const business = "e.kind IN ('render','store','operation','request','handles','inner','call','event')";

class SavedMap {
  readonly #db: Database;
  readonly generation: string;
  readonly saved: number;
  readonly gaps = new Set<string>();
  readonly #nodes = new Map<number, Node>();
  readonly #maxNodes: number;
  #links: number;

  readonly #ledger: Database | undefined;
  readonly claims: ReturnType<typeof claims>;

  details(page: Page, route: string, nodes: Node[]) {
    const [samples, controls, regressed] = pageHints(this.#db, page.id, page.route, "", "", 100);
    const counts = this.#db
      .prepare<[number, number], number>(
        `SELECT max((SELECT count(*) FROM page_locators WHERE page_id=? AND ${reusableIntent}),(SELECT count(*) FROM route_samples WHERE page_id=?))`,
      )
      .pluck()
      .get(page.id, page.id);
    if (counts && counts > 100) this.gaps.add("Additional route samples or controls omitted.");
    const visiting = existingTests(this.#db, page.id, 10_000);
    const known = new Set(visiting.map((test) => test.id));
    const partial = this.#componentTests(nodes).filter((test) => !known.has(test.id));
    const directIds = new Set([...known, ...partial.map((t) => t.id)]);
    const shared = this.#sharedTests(nodes).filter((test) => !directIds.has(test.id));
    const tests = [...visiting, ...partial]
      .slice(0, pageLimits.tests)
      .map(({ id, repo, path, title, line, checks }) => ({
        file: shown(`${repo}:${path}`),
        title,
        line,
        revision: this.digest(repo, path) ?? "",
        checks: checks.map(([, text]) => text),
        ...(known.has(id) ? {} : { link: "component only, page unknown" }),
      }));
    const candidateTests = shared.slice(0, pageLimits.tests).map(({ repo, path, title, line, checks }) => ({
      file: shown(`${repo}:${path}`),
      title,
      line,
      revision: this.digest(repo, path) ?? "",
      checks: checks.map(([, text]) => text),
      link: "shared selector candidate",
    }));
    if (shared.length > pageLimits.tests)
      this.gaps.add("Additional shared selector test candidates omitted.");
    const testCount = visiting.length + partial.length;
    const appFacts = this.#ledger
      ? (() => {
          try {
            return queryFacts(this.#ledger, { route_scope: route, limit: 20 }).facts.map(
              ({ fact_id, summary, role, build, source_ref }) => ({
                id: fact_id,
                summary,
                role,
                build,
                source: source_ref,
              }),
            );
          } catch {
            return [];
          }
        })()
      : [];
    return {
      samples,
      controls,
      regressed,
      tests,
      candidateTests,
      testCount,
      appFacts,
      ...findings(this.#ledger, route),
    };
  }

  #sharedTests(nodes: Node[]) {
    const ids = nodes.filter((n) => n.kind === "component").map((n) => n.id);
    if (!ids.length) return [];
    const found = this.#db
      .prepare<[string], number>(`SELECT DISTINCT u.src_node_id FROM unresolved_refs u
      JOIN locator_cache l ON l.intent = u.target_symbol
      WHERE u.reason = 'ambiguous test selector' AND l.owner_node_id IN (SELECT value FROM json_each(?))
      ORDER BY u.src_node_id LIMIT 101`)
      .pluck()
      .all(JSON.stringify(ids));
    if (found.length > 100) {
      this.gaps.add("Additional shared selector test candidates omitted.");
      found.pop();
    }
    return this.load(new Set(found)).map(({ id, repo, path, name, line, item }) => ({
      id,
      repo,
      path,
      title: name,
      line,
      checks: item.checks,
    }));
  }

  #componentTests(nodes: Node[]) {
    const ids = nodes.filter((n) => n.kind === "component").map((n) => n.id);
    const found = this.#db
      .prepare<[string], number>(`SELECT DISTINCT src FROM code_edges
      WHERE kind='interacts_with' AND dst IN (SELECT value FROM json_each(?)) ORDER BY src LIMIT 1000`)
      .pluck()
      .all(JSON.stringify(ids));
    return this.load(new Set(found)).map(({ id, repo, path, name, line, item }) => {
      return { id, repo, path, title: name, line, checks: item.checks };
    });
  }

  root(repo: string) {
    return this.#db
      .prepare<[string], string>("SELECT root FROM repos WHERE repo_id=? AND last_synced_ms IS NOT NULL")
      .pluck()
      .get(repo);
  }

  supported(repo: string, patterns: string[]) {
    return this.#db
      .prepare<[string, string], string>(`SELECT route_pattern FROM pages
      JOIN page_nodes USING(page_id) JOIN code_nodes USING(node_id) JOIN indexed_files USING(file_id)
      WHERE route_pattern IN (SELECT value FROM json_each(?)) GROUP BY route_pattern
      HAVING count(*)=1 AND repo_id=? AND attrs IS NOT NULL AND kind='route'
      AND NOT coalesce(json_extract(attrs,'$.ambiguous'),0) ORDER BY route_pattern`)
      .pluck()
      .all(JSON.stringify(patterns), repo);
  }

  constructor(db: Database, maxNodes: number, path: string, ledger?: Database) {
    this.#db = db;
    this.generation = this.meta("generation");
    this.saved = Number(this.meta("saved_ms"));
    this.#maxNodes = maxNodes;
    this.#ledger = ledger;
    this.claims = ledger ? claims(ledger, this, path) : [];
    this.#links = Math.max(maxNodes * 4, 32000);
  }

  meta(key: string) {
    return this.#db.prepare<[string], string>("SELECT value FROM meta WHERE key=?").pluck().get(key) ?? "";
  }

  sources() {
    return v.parse(v.array(v.string()), JSON.parse(this.meta("sources") || "[]"));
  }

  offline() {
    return this.#db
      .prepare<[], string>("SELECT repo_id FROM repos WHERE last_synced_ms IS NULL LIMIT 256")
      .pluck()
      .all();
  }

  warnings(repo: string) {
    const rows = this.#db
      .prepare<[string], Warning>(`${selectWarnings} WHERE repo_id=? ORDER BY ref_id LIMIT 10001`)
      .all(repo);
    if (rows.length > 10000) this.gaps.add("Additional warnings omitted.");
    return rows.slice(0, 10000);
  }

  unresolved(nodes: Node[]) {
    const ids = JSON.stringify(nodes.map((n) => n.id));
    const rows = this.#db
      .prepare<
        [string, string],
        Warning
      >(`${selectWarnings} WHERE src_node_id IN (SELECT value FROM json_each(?))
      UNION ALL ${selectWarnings} WHERE src_node_id IS NULL AND reason LIKE 'Gap: file changed%' AND file_id IN
      (SELECT file_id FROM code_nodes WHERE node_id IN (SELECT value FROM json_each(?))) LIMIT 1001`)
      .all(ids, ids);
    if (rows.length > 1000) this.gaps.add("Additional unresolved references omitted.");
    return rows.slice(0, 1000);
  }

  page(target: string) {
    const route = mappedRoute(this.#db, target, { ignoreCase: true });
    if (!route) return;
    return this.#db
      .prepare<[string], Page>(
        "SELECT page_id id,route_pattern route,churn_30d churn,frame_chain frame FROM pages WHERE route_pattern=?",
      )
      .get(route);
  }

  named(target: string) {
    if (/^\d{1,15}$/.test(target)) return this.load(new Set([Number(target)]));
    const [file = "", symbol] = target.split("#");
    const colon = file.indexOf(":");
    if (symbol || /\.(?:[mc]?[jt]sx?|gql|graphql|cs|json|ya?ml)$/i.test(file)) {
      const nodes =
        colon < 0
          ? this.select("rel_path=?", [file])
          : this.select("repo_id=? AND rel_path=?", [file.slice(0, colon), file.slice(colon + 1)]);
      return nodes.filter((n) => !symbol || n.name === symbol);
    }
    const hits = this.select("name=? COLLATE NOCASE", [target]);
    const exact = hits.filter((n) => n.name === target);
    if (exact.length || hits.length || !/^\w+$/.test(target)) return exact.length ? exact : hits;
    return this.select("kind='service' AND name GLOB ?", [`${target}.*`]);
  }

  search(terms: string[]) {
    const query = terms
      .slice(0, 24)
      .map((term) => `"${term.replaceAll('"', '""')}"`)
      .join(" OR ");
    if (!query) return [];
    const matching = (kind: string) =>
      this.#db
        .prepare<
          [string],
          number
        >(`SELECT code_fts.rowid FROM code_fts(?) JOIN code_nodes ON node_id=code_fts.rowid
        WHERE kind${kind}'test' ORDER BY rank,code_fts.rowid LIMIT 257`)
        .pluck()
        .all(query);
    const code = matching("<>");
    const ids = code.length ? code : matching("=");
    if (ids.length > 256) this.gaps.add("Additional keyword matches omitted.");
    return this.load(new Set(ids.slice(0, 256)));
  }

  digest(repo: string, path: string) {
    return this.#db
      .prepare<[string, string], string>(
        "SELECT blake3_hash FROM indexed_files WHERE repo_id=? AND rel_path=?",
      )
      .pluck()
      .get(repo, path);
  }

  memories(route: string) {
    const [lines, more] = pageMemories(this.#db, route);
    if (more) this.gaps.add("Additional saved controls or route samples omitted.");
    return lines;
  }

  endpoints(path: string) {
    const found = this.#db
      .prepare<[], { id: number; name: string }>(
        "SELECT node_id id,name FROM code_nodes WHERE kind IN ('api','contract') LIMIT 8001",
      )
      .all();
    if (found.length > 8000) this.gaps.add("Additional HTTP actions omitted.");
    return this.load(new Set(found.filter((n) => matches(n.name, path)).map((n) => n.id)));
  }

  pages(roots: Node[]) {
    const sql = `SELECT page_id id,route_pattern route,churn_30d churn,frame_chain frame,node_id root
    FROM pages JOIN page_nodes USING(page_id) WHERE node_id IN (SELECT value FROM json_each(?)) LIMIT 8001`;
    const rows = this.#db
      .prepare<[string], Page & { root: number }>(sql)
      .all(JSON.stringify(roots.map((n) => n.id)));
    if (rows.length > 8000) this.gaps.add("Additional Pages omitted.");
    return rows.slice(0, 8000);
  }

  roots(page: Page) {
    return this.select("node_id IN (SELECT node_id FROM page_nodes WHERE page_id=?) AND kind='route'", [
      page.id,
    ]);
  }

  upstream(starts: number[], { cap = 50_000, narrow = false, stop = true } = {}): Upstream {
    const from = JSON.stringify(starts);
    const kinds = narrow ? business : traced;
    const ids = this.#db
      .prepare<
        [string, string, number],
        number
      >(`WITH RECURSIVE start(id) AS (SELECT value FROM json_each(?)),
      hub(id) AS MATERIALIZED (${hubs} AND e.dst NOT IN start GROUP BY e.dst HAVING count(DISTINCT e.src)>10),
      up(id) AS (SELECT value FROM json_each(?) UNION
        SELECT e.src FROM up CROSS JOIN code_edges e ON e.dst=up.id WHERE (up.id NOT IN hub OR NOT ${Number(stop)}) AND ${kinds} LIMIT ?)
      SELECT id FROM up`)
      .pluck()
      .all(from, from, cap + 1);
    if (ids.length > cap)
      this.gaps.add(`partial: impact stopped at ${cap} definitions. Paths remaining unknown.`);
    const visited = JSON.stringify(ids.slice(0, cap));
    const helpers = this.#db
      .prepare<
        [string, string],
        { id: number; callers: number }
      >(`SELECT e.dst id, count(DISTINCT e.src) callers FROM code_nodes n CROSS JOIN code_edges e ON e.dst=n.node_id
      WHERE n.kind='function' AND e.kind IN ('call','event') AND e.dst IN (SELECT value FROM json_each(?))
      AND e.dst NOT IN (SELECT value FROM json_each(?)) GROUP BY e.dst HAVING count(DISTINCT e.src)>10`)
      .all(visited, from);
    const stopped = stop ? helpers : [];
    const edges = this.#db
      .prepare<[string, string], Edge>(`SELECT src,dst,kind FROM code_edges e
      WHERE dst IN (SELECT value FROM json_each(?)) AND dst NOT IN (SELECT value FROM json_each(?)) AND ${kinds}`)
      .all(visited, JSON.stringify(stopped.map((s) => s.id)));
    return { ids: ids.slice(0, cap), edges, stopped };
  }

  controls(nodes: Node[]) {
    return this.#db
      .prepare<
        [string],
        Control
      >(`SELECT owner_node_id owner,intent,strategy,selector_value value,name,element_kind role,
      from_source source FROM locator_cache WHERE owner_node_id IN (SELECT value FROM json_each(?))
      ORDER BY owner_node_id,intent LIMIT 1000`)
      .all(JSON.stringify(nodes.map((n) => n.id)));
  }

  samples(pages: Page[]) {
    return this.#db
      .prepare<
        [string],
        { page: number; path: string }
      >(`SELECT page_id page,sample_path path FROM route_samples
      WHERE page_id IN (SELECT value FROM json_each(?)) ORDER BY updated_ms DESC,sample_path LIMIT 1000`)
      .all(JSON.stringify(pages.map((page) => page.id)));
  }

  tested(nodes: number[], kind: "visits" | "interacts_with") {
    const found = this.#db
      .prepare<[string, string], number>(
        "SELECT DISTINCT dst FROM code_edges WHERE dst IN (SELECT value FROM json_each(?)) AND kind=?",
      )
      .pluck()
      .all(JSON.stringify(nodes), kind);
    return new Set(found);
  }

  private select(where: string, params: (string | number)[]) {
    const stmt = this.#db.prepare<(string | number)[], Row>(`${selectNodes} WHERE ${where} LIMIT ?`);
    const found: Node[] = [];
    for (const row of stmt.iterate(...params, this.#maxNodes + 1)) {
      let node = this.#nodes.get(row.id);
      if (!node) {
        if (this.#nodes.size === this.#maxNodes) {
          this.gaps.add(
            `partial: stopped (nodes ${this.#maxNodes + 1} > ${this.#maxNodes}). Paths remaining unknown.`,
          );
          break;
        }
        node = decode(row);
        this.#nodes.set(node.id, node);
      }
      found.push(node);
    }
    return found;
  }

  load(ids: Set<number>) {
    const missing = [...ids].filter((id) => !this.#nodes.has(id));
    if (missing.length) this.select("node_id IN (SELECT value FROM json_each(?))", [JSON.stringify(missing)]);
    return [...ids].flatMap((id) => this.#nodes.get(id) ?? []);
  }

  edges(front: Node[]) {
    const rows = this.#db
      .prepare<[string, number], Edge>(
        "SELECT src,dst,kind FROM code_edges WHERE src IN (SELECT value FROM json_each(?)) LIMIT ?",
      )
      .all(JSON.stringify(front.map((n) => n.id)), this.#links + 1);
    if (rows.length > this.#links) {
      this.gaps.add("Link limit reached. Paths remaining unknown.");
      rows.pop();
    }
    this.#links -= rows.length;
    return rows;
  }
}
export type Lookup = SavedMap;

function optionalLedger(path: string) {
  try {
    return verifiedSnapshot(path, ledgerSchema);
  } catch {
    return;
  }
}

export class MapUnavailable extends Error {
  readonly reason: "absent" | "incompatible";
  constructor(reason: "absent" | "incompatible") {
    super();
    this.reason = reason;
  }
}

function snapshot(path: string) {
  try {
    return verifiedSnapshot(path, mapSchema);
  } catch (error) {
    if (error instanceof MissingDatabase) throw new MapUnavailable("absent");
    throw error;
  }
}

export function readMap<T>(
  path: string,
  maxNodes: number,
  ledgerPath: string | undefined,
  read: (map: Lookup) => T,
) {
  const db = snapshot(path);
  const ledger = ledgerPath ? optionalLedger(ledgerPath) : undefined;
  try {
    const map = new SavedMap(db, maxNodes, path, ledger);
    if (ledgerPath && !ledger) map.gaps.add("Ledger unavailable. Requirements and Findings unknown.");
    const revision = map.meta("extraction_revision");
    if (!map.generation || !/^[1-9]\d*$/.test(revision) || !Number.isSafeInteger(Number(revision)))
      throw new Error("Incomplete map. Run map sync before lookup.");
    if (Number(revision) !== EXTRACTION_REVISION) throw new MapUnavailable("incompatible");
    return read(map);
  } finally {
    ledger?.close();
    db.close();
  }
}
