import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach, expect, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectMap } from "../src/store/db.ts";
import { lookupMap } from "../src/surface/map-lookup.ts";

let root: string, map: string, ledger: string;
const put = (path: string, source: string) => writeFileSync(join(root, path), source);
const run = (...openapi_files: string[]) =>
  syncMap(map, [{ root, id: "web", role: "frontend", openapi_files }]);
const read = () => lookupMap(map, ledger, { mode: "trace", target: "/pricing" });
const spec = (schema: unknown) =>
  JSON.stringify({
    openapi: "3.0.3",
    paths: {
      "/rate/{id}": {
        get: {
          parameters: [{ in: "query", name: "term", required: true, schema }],
          responses: { 200: { description: "ok" } },
        },
      },
    },
  });
beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "schema-map-"));
  map = join(root, "map.db");
  ledger = join(root, "ledger.db");
  put(
    "Pricing.tsx",
    'export function Pricing(){client.get("/rate/1"); return <form/>} export const routes=[{path:"/pricing",component:Pricing}];',
  );
  return () => rmSync(root, { recursive: true, force: true });
});
test("index regular contracts only and ignore private, out-of-root, oversized and linked paths", () => {
  mkdirSync(join(root, "specs"));
  const content = spec({ type: "number", minimum: 5 });
  put("specs/openapi.json", content);
  mkdirSync(join(root, ".private"));
  put(".private/openapi.yaml", content);
  put("appsettingsProd.json", content);
  put("appsettings-qa.json", content);
  put("appsettings.staging.json", content);
  put("private-secret.yaml", content);
  symlinkSync("specs/openapi.json", join(root, "link.yaml"));
  put("swagger.yml", content.padEnd(2 * 1024 * 1024 + 1));
  const sync = () =>
    run(
      "appsettingsProd.json",
      "appsettings-qa.json",
      "appsettings.staging.json",
      "private-secret.yaml",
      "link.yaml",
      "../outside.json",
    );
  const result = sync();
  expect(result.parsed).toBe(2);
  expect(result.warnings.some((w) => w.reason.includes("2 MiB"))).toBe(true);
  expect(sync().reused).toBe(2);
  expect(read()).toContain("query.term min 5");
  const db = connectMap(map);
  try {
    expect(db.prepare("SELECT rel_path FROM indexed_files ORDER BY rel_path").pluck().all()).toEqual([
      "Pricing.tsx",
      "specs/openapi.json",
    ]);
    expect(
      db
        .prepare("SELECT value FROM schema_constraints WHERE field='query.term' AND rule='min'")
        .pluck()
        .get(),
    ).toBe("5");
  } finally {
    db.close();
  }
});
test.each(["https://private.invalid/model", "../../outside.json", "#/components/schemas/Loop"])(
  "unsupported refs stay gaps on warm traces, without revealing input %s",
  (reference) => {
    const doc = JSON.parse(spec({ $ref: reference }));
    doc.components = { schemas: { Loop: { $ref: reference } } };
    put("openapi.yml", JSON.stringify(doc));
    for (const result of [run(), run()]) {
      expect(result.warnings.some((w) => w.reason.startsWith("Note: OpenAPI"))).toBe(true);
      const text = read();
      expect(text).toMatch(/Gap: .*OpenAPI/);
      expect(text).not.toContain(reference);
    }
  },
);
test("a shared route can have one matching contract and one backend implementation", () => {
  mkdirSync(join(root, "server"));
  put(
    "server/Rate.cs",
    '[Route("rate")] class RateController { [HttpGet("{id}")] public int Get(int id) => 1; }',
  );
  put("openapi.json", spec({ type: "number", maximum: 99 }));
  run();
  const db = connectMap(map);
  try {
    expect(
      db
        .prepare(
          "SELECT rel_path FROM code_edges e JOIN code_nodes n ON e.dst=n.node_id JOIN indexed_files USING(file_id) WHERE e.kind IN ('request','handles') ORDER BY rel_path",
        )
        .pluck()
        .all(),
    ).toEqual(["openapi.json", "server/Rate.cs"]);
  } finally {
    db.close();
  }
});

test("numeric and textual enum values produce distinct options", () => {
  const options = (entry: string | number) => {
    put("openapi.json", spec({ enum: [entry] }));
    run();
    return read();
  };
  expect(options(1)).toContain("query.term enum 1");
  expect(options("1")).toContain('query.term enum "1"');
});
