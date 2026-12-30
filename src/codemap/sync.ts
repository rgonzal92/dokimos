import { extname } from "node:path";
import type { FrameRoute } from "../core/config.ts";
import { citations, previous, publish } from "../store/codemap/publish.ts";
import type { Indexed, Repo, Scan, Summary } from "../store/codemap/types.ts";
import { capture, digest, type Git } from "./_files.ts";
import { link } from "./_graph.ts";
import { discover } from "./_specs.ts";
import { sourceGeneration } from "./changes.ts";
import * as cs from "./csharp/index.ts";
import { openapi } from "./openapi.ts";
import { bindInputs, project } from "./ts/index.ts";

type Options = {
  setup?: boolean;
  full?: boolean;
  git?: Git;
  now?: () => number;
  frameRoutes?: readonly FrameRoute[];
};
type Inputs = ReturnType<typeof capture>;
type Previous = ReturnType<typeof previous>;
type Analysis = ReturnType<typeof project>;
function isTest(repo: Repo, path: string) {
  return repo.role === "tests" || /\.spec\.[cm]?[jt]sx?$/.test(path);
}
function inputs(program: Analysis, repo: Repo, path: string) {
  const deps = new Set(program.dependencies(path));
  if (isTest(repo, path)) {
    let pending = [...deps];
    for (let hop = 1; hop < 6 && pending.length; hop++) {
      const current = pending;
      pending = [];
      for (const dep of current)
        for (const target of program.dependencies(dep)) {
          if (deps.has(target)) continue;
          deps.add(target);
          pending.push(target);
        }
    }
  }
  return [...deps];
}
function extract(data: Inputs, program: Analysis, path: string, dependencies: string): Summary {
  const repo = data.repo;
  const contract = data.contracts.get(path);
  if (contract !== undefined) return { dependencies, ...openapi(contract) };
  if (path.endsWith(".md")) return { dependencies, symbols: [] };
  if (path.endsWith(".cs"))
    return { dependencies, symbols: cs.extractCsharp(data.files.get(path) ?? "", path, true) };
  if (isTest(repo, path))
    return { dependencies, symbols: [], specs: discover(program.program, path, repo.id) };
  return { dependencies, symbols: program.extract(path) };
}

function analyze(data: Inputs, cache: Previous, frameRoutes: readonly FrameRoute[]) {
  const { repo, hashes, files } = data;
  const analyzer = project(repo.root, files);
  const config = digest(
    JSON.stringify([
      repo,
      [...hashes].filter(([path]) => path.endsWith(".json") && !data.contracts.has(path)),
    ]),
  );
  const indexed: Indexed[] = [];
  let reused = 0;
  for (const [path, hash] of hashes) {
    if (!data.contracts.has(path) && (path.endsWith(".json") || path === "index.scip")) continue;
    const deps = inputs(analyzer, repo, path).map((ref) => [ref, hashes.get(ref)]);
    const dependencies = digest(JSON.stringify([config, deps]));
    const prior = cache.saved.get(`${repo.id}/${path}`);
    let summary: Summary;
    if (hash === prior?.hash && dependencies === prior.summary.dependencies) {
      summary = prior.summary;
      reused++;
    } else summary = extract(data, analyzer, path, dependencies);
    for (const note of summary.notes ?? [])
      data.warnings.push({ repo: repo.id, path, line: 1, reason: `Note: ${note}` });
    indexed.push({
      path,
      hash,
      lang: extname(path).slice(1),
      changes: data.churn.get(path) ?? 0,
      summary,
      symbols: structuredClone(summary.symbols),
    });
  }
  bindInputs(new Map(indexed.filter((f) => f.lang !== "cs").map((f) => [f.path, f.symbols])), frameRoutes);
  const backend = new Map(indexed.filter((f) => f.lang === "cs").map((f) => [f.path, f.symbols]));
  if (backend.size) {
    cs.bindCsharp(backend);
    if (data.scip) cs.enrichScip(data.scip, backend);
  }
  return { files: indexed, reused, parsed: indexed.length - reused };
}

function scan(input: Inputs, cache: Previous, frameRoutes: readonly FrameRoute[]): Scan {
  const { repo, tracked, head, generation, warnings, missing } = input;
  return { repo, tracked, head, generation, warnings, missing, ...analyze(input, cache, frameRoutes) };
}

export class IndexFailure extends Error {}

function indexing<T>(options: Options, run: () => T): T {
  try {
    return run();
  } catch (cause) {
    if (!options.setup) throw cause;
    throw new IndexFailure("Source indexing failed.", { cause });
  }
}

export function syncMap(mapDbPath: string, repos: readonly Repo[], options: Options = {}) {
  if (!repos.length || new Set(repos.map((r) => r.id)).size !== repos.length)
    throw new Error("Configure distinct source repositories.");
  const cache = previous(mapDbPath, !!options.full);
  const cited = citations(mapDbPath);
  const { inputs, scans, graph } = indexing(options, () => {
    const inputs = repos.map((repo) =>
      capture(repo, cache.tracked.has(repo.id), options.git, cited.get(repo.id)),
    );
    const scans = inputs.map((input) => scan(input, cache, options.frameRoutes ?? []));
    return { inputs, scans, graph: link(scans) };
  });
  const generation = sourceGeneration(scans);
  const now = (options.now ?? Date.now)();
  const { seeded, changed } = publish(
    mapDbPath,
    { setup: !!options.setup, full: !!options.full, scans, graph, now, generation, stamp: cache.stamp },
    () => indexing(options, () => inputs.flatMap((input) => input.validate())),
  );
  const totals = new Map<string, number>();
  for (const { repo } of graph.nodes) totals.set(repo, (totals.get(repo) ?? 0) + 1);
  const fileHashes = new Map<string, string>();
  for (const s of scans) for (const f of s.files) fileHashes.set(`${s.repo.id}:${f.path}`, f.hash);
  return {
    sources: scans.map(({ repo, missing, files }) => ({
      id: repo.id,
      missing,
      files: files.length,
      nodes: totals.get(repo.id) ?? 0,
    })),
    generation,
    seeded,
    pages: graph.seeds.size,
    warnings: [...graph.warnings, ...changed],
    parsed: scans.reduce((n, s) => n + s.parsed, 0),
    reused: scans.reduce((n, s) => n + s.reused, 0),
    fileHashes,
  };
}
