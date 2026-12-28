import { hash } from "node:crypto";
import { dirname, join, resolve } from "node:path";
import type { Database } from "better-sqlite3";
import * as v from "valibot";
import { loadConfig } from "../../core/config.ts";
import { declaredPageRoute } from "../../core/endpoints.ts";
import { personalStorage, readAllowlist, readRegular } from "../../core/files.ts";
import { shown } from "../../core/sanitize.ts";

type Inputs = {
  digest: (repo: string, path: string) => string | undefined;
  root: (repo: string) => string | undefined;
  supported: (repo: string, patterns: string[]) => string[];
  gaps: Set<string>;
};
type Config = ReturnType<typeof loadConfig>;
type RecordRow = {
  id: string;
  purpose: string;
  repo: string;
  path: string;
  digest: string;
  declaration: string;
};
type Context = { workspace: string; map: Inputs; config: Config; grants: Set<string> };

const text = v.string();
const labels = v.array(text);
const scope = v.strictObject({ application: text, include: labels, exclude: labels, prerequisites: labels });
const record = v.strictObject({
  subject: text,
  relation: text,
  target: text,
  scope: text,
  reason: text,
  source: text,
  line: v.pipe(v.number(), v.safeInteger(), v.minValue(1)),
  digest: v.pipe(text, v.regex(/^[\da-f]{64}$/)),
  when: v.optional(v.unknown()),
  bound: v.optional(v.pipe(v.number(), v.safeInteger())),
  role: v.optional(text),
  build: v.optional(text),
  general: v.optional(scope),
});
type Fact = v.InferOutput<typeof record>;
const checkpoints = new Map([
  ["Render", "Ready Page shows usable content"],
  ["Interact", "Ordinary interaction leaves the Page responsive without a crash"],
  ["Persist", "After one authorized confirmed save, reopening shows the saved change"],
  ["Withhold", "User-facing screen shows no raw exception"],
]);

const condition = v.strictObject({
  op: v.picklist(["all", "any", "not", "eq", "min", "max", "present"]),
  key: v.optional(text),
  value: v.optional(v.union([v.boolean(), text, v.number()])),
  terms: v.optional(v.array(v.unknown())),
});
type Term = { op: string; key?: string; value?: string | boolean | number; terms?: Term[] };
function canonical(input: unknown, depth = 0): Term {
  if (depth > 8) throw new Error("Condition nesting exceeds the limit.");
  const { op, key, value, terms } = v.parse(condition, input);
  return { op, key, value, terms: terms?.map((t) => canonical(t, depth + 1)) };
}
function wording({ op, key, value, terms }: Term): string {
  if (terms) return `${op}(${terms.map(wording).join(", ")})`;
  return [key, op, value].filter((v) => v !== undefined).join(" ");
}

function allowlist(workspace: string) {
  try {
    const path = personalStorage();
    if (path === workspace || path.startsWith(`${workspace}/`)) return new Set<string>();
    return readAllowlist("knowledge.allow");
  } catch {
    return new Set<string>();
  }
}

function generalScope(ctx: Context, row: RecordRow, d: Fact) {
  const g = d.general;
  if (!g) return row.purpose !== "general_qa";
  const pages = [...g.include, ...g.exclude];
  return (
    ["requirement", "general_qa"].includes(row.purpose) &&
    d.role &&
    d.build &&
    d.subject === "Page" &&
    d.relation === "requires" &&
    g.application === ctx.config.app.base_url &&
    checkpoints.has(d.target) &&
    !d.when &&
    g.include.length > 0 &&
    g.include.length + g.exclude.length <= 50 &&
    new Set(pages).size === pages.length &&
    pages.every((p) => shown(p) === p && !p.includes("#") && declaredPageRoute(p) === p) &&
    g.prerequisites.length > 0 &&
    g.prerequisites.length <= 20 &&
    g.prerequisites.every((p) => p.trim())
  );
}

function current(ctx: Context, row: RecordRow, d: Fact) {
  const spec = ctx.config.knowledge.find((s) => s.id === row.id);
  if (!spec) return;
  try {
    if (declaration(ctx, spec).row.declaration !== JSON.stringify(d)) return;
    if (!d.general) return d;
    const include = ctx.map.supported(row.repo, d.general.include);
    if (include.length) return { ...d, general: { ...d.general, include } };
  } catch {
    return;
  }
}
function identity(ctx: Context, row: RecordRow, d: Fact) {
  const { map, workspace, config } = ctx;
  const spec = config.knowledge.find((s) => s.id === row.id);
  const purpose = row.purpose === "general_qa" ? "requirement" : row.purpose;
  if (!spec || spec.purpose !== purpose || row.repo !== (spec.source_repo || spec.repo)) return;
  const root = map.root(spec.repo);
  const configured = config.repos.find((r) => r.id === spec.repo);
  if (!root || !configured || resolve(workspace, configured.root) !== resolve(workspace, root)) return;
  if (spec.source_repo && !["setting", "contract"].includes(purpose)) return;
  if (purpose === "requirement" && !d.source.endsWith(".md")) return;
  if (purpose === "observation" && !d.build) return;
  if (!generalScope(ctx, row, d)) return;
  const descriptor = {
    id: spec.id,
    repo: spec.repo,
    file: spec.file,
    purpose,
    revision: spec.revision,
    ...(spec.source_repo ? { source_repo: spec.source_repo } : {}),
  };
  const parts: unknown[] = [workspace, resolve(workspace, root), descriptor, d];
  if (d.general) parts.push(checkpoints.get(d.target));
  return hash("sha256", JSON.stringify(parts));
}

function verified(ctx: Context, row: RecordRow) {
  const parsed = v.safeParse(record, JSON.parse(row.declaration));
  if (!parsed.success) return;
  const d = parsed.output;
  if (d.source !== row.path || d.digest !== row.digest || row.digest !== ctx.map.digest(row.repo, row.path))
    return;
  const condition = d.when === undefined ? undefined : canonical(d.when);
  const fact = { ...d, when: condition };
  if (!fact.role) delete fact.role;
  if (!fact.build) delete fact.build;
  const grant = identity(ctx, row, fact);
  if (!grant) return;
  if (["requirement", "general_qa", "observation"].includes(row.purpose) && !ctx.grants.has(grant)) {
    ctx.map.gaps.add("Evidence Declaration withheld. Check personal approval.");
    return;
  }
  const checked = current(ctx, row, fact);
  if (checked) return { ...checked, grant };
}

function format(row: RecordRow, d: NonNullable<ReturnType<typeof verified>>) {
  const required = ["requirement", "general_qa"].includes(row.purpose);
  const label = required
    ? "expected"
    : row.purpose === "observation"
      ? "observed"
      : row.purpose === "link"
        ? "Code Lead"
        : "declared";
  const place = [d.scope, d.role, d.build].filter(Boolean).join("/");
  const detail = [d.subject, d.relation, d.target, d.bound].filter((x) => x !== undefined).join(" ");
  const condition = d.when ? ` if ${wording(canonical(d.when))}` : "";
  const general = d.general;
  const extra = general
    ? ` · ${checkpoints.get(d.target)} · ${general.application} include ${general.include.join(", ")} exclude ${general.exclude.join(", ")} needs ${general.prerequisites.join(", ")}`
    : "";
  return {
    id: row.id,
    repo: row.repo,
    subject: d.subject,
    required,
    grant: d.grant,
    role: d.role,
    build: d.build,
    general,
    relation: d.relation,
    target: d.target,
    place,
    text: `${label} [${shown(row.id)} ${place}] ${detail}${condition} because ${d.reason}${extra}`,
    source: shown(`${row.repo}:${row.path}:${d.line}`),
  };
}

function saved(db: Database) {
  return db
    .prepare<[], RecordRow>(`SELECT declaration_id id,purpose,repo_id repo,rel_path path,digest,declaration
   FROM evidence_declarations ORDER BY purpose IN ('requirement','general_qa') DESC,declaration_id LIMIT 257`)
    .all();
}

export function claims(db: Database, map: Inputs, path: string) {
  const found: ReturnType<typeof format>[] = [];
  const rows = saved(db);
  if (!rows.length) return found;
  if (rows.length > 256) map.gaps.add("Additional Evidence Declarations omitted.");
  const workspace = resolve(dirname(path), "..");
  try {
    const config = loadConfig(join(dirname(path), "config.toml"), { safe: true });
    const ctx = { workspace, map, config, grants: allowlist(workspace) };
    for (const row of rows.slice(0, 256)) {
      const fact = verified(ctx, row);
      if (fact) found.push(format(row, fact));
      else map.gaps.add("Stale or withheld Evidence Declaration. Check the cited source and personal grant.");
    }
  } catch {
    map.gaps.add("Evidence Declarations withheld. Check settings and citations.");
  }
  return found;
}

function declaration(ctx: Context, spec: Config["knowledge"][number]) {
  const root = ctx.map.root(spec.repo),
    repo = spec.source_repo || spec.repo;
  const sourceRoot = ctx.map.root(repo);
  if (!root || !sourceRoot) throw new Error("Missing evidence root.");
  const bytes = readRegular(resolve(ctx.workspace, root, spec.file), { limit: 16384 });
  const d = v.parse(record, JSON.parse(new TextDecoder("utf8", { fatal: true }).decode(bytes)));
  if (
    !/^(?:[\w-]+\/)*[\w-][\w.-]*\.(md|[cm]?[tj]sx?|cs|graphql|gql)$/i.test(d.source) ||
    ((spec.source_repo || spec.purpose === "link") && d.source.endsWith(".md"))
  )
    throw new Error("Check the cited source.");
  const source = readRegular(resolve(ctx.workspace, sourceRoot, d.source), {
    private: false,
    limit: 2_000_000,
  });
  if (hash("sha256", source) !== d.digest || d.line > source.toString("utf8").trimEnd().split("\n").length)
    throw new Error("Stale evidence source.");
  if (d.when !== undefined) d.when = canonical(d.when);
  if (!d.build) delete d.build;
  if (!d.role) delete d.role;
  const row = {
    id: spec.id,
    purpose: spec.purpose,
    repo,
    path: d.source,
    digest: d.digest,
    declaration: JSON.stringify(d),
  };
  const grant = identity(ctx, row, d);
  if (!grant) throw new Error("Invalid declaration.");
  return { row, grant };
}
export function declarations(workspace: string, config: Config, file?: string) {
  const roots = new Map(config.repos.map((r) => [r.id, resolve(workspace, r.root)]));
  const map = {
    root: (repo: string) => roots.get(repo),
    digest: () => undefined,
    supported: () => [],
    gaps: new Set<string>(),
  };
  const ctx = { workspace, map, config, grants: allowlist(workspace) };
  const entries = [];
  for (const spec of config.knowledge) {
    if (
      file &&
      (resolve(roots.get(spec.repo) ?? "", spec.file) !== resolve(file) ||
        spec.source_repo ||
        ["setting", "contract"].includes(spec.purpose))
    )
      continue;
    try {
      entries.push(declaration(ctx, spec));
    } catch {
      map.gaps.add("Missing or stale declaration. Check the evidence inputs.");
    }
  }
  if (file && entries.length !== 1) throw new Error("Choose a single current local declaration.");
  return { entries, gaps: [...map.gaps] };
}
export function publishDeclarations(db: Database, rows: RecordRow[]) {
  if (!rows.length) return;
  const put = db.prepare(`INSERT OR REPLACE INTO evidence_declarations
    SELECT @id,@purpose,@repo,@path,@digest,@declaration WHERE NOT EXISTS (
      SELECT 1 FROM evidence_declarations WHERE declaration_id=@id AND purpose=@purpose
      AND repo_id=@repo AND rel_path=@path AND digest=@digest AND declaration=@declaration)`);
  db.transaction(() => {
    for (const row of rows) put.run(row);
  }).immediate();
}
