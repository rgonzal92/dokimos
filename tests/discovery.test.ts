import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { beforeEach, expect, test } from "vitest";
import { connectMap } from "../src/store/db.ts";
import { Server } from "../src/surface/mcp.ts";

let cwd: string;
const file = (path: string) => join(cwd, path);
function sync() {
  const result = execFileSync(process.execPath, [resolve("src/surface/cli.ts"), "map", "sync"], {
    cwd,
    encoding: "utf8",
    env: { HOME: cwd, PATH: process.env.PATH },
  });
  return result.match(/Generation ([0-9a-f]{64})/)?.[1];
}

beforeEach(() => {
  cwd = mkdtempSync(join(tmpdir(), "discovery-"));
  mkdirSync(file(".dokimos"), { mode: 0o700 });
  mkdirSync(file("ui"));
  writeFileSync(
    file(".dokimos/config.toml"),
    '[app]\nbase_url="https://app.test"\n[[repos]]\nid="ui"\nrole="frontend"\nroot="ui"\n',
  );
  writeFileSync(
    file("ui/view.tsx"),
    `
    function Banner(){return <input required/>}
    function One(){return <Banner/>}
    function Two(){return <Banner/>}
    const one=<Route path="/one" element={<One/>}/>
    const two=<Route path="/two" element={<Two/>}/>
  `,
  );
  return () => rmSync(cwd, { recursive: true, force: true });
});

async function query(server: Server, args: object, plan_id: string | undefined) {
  const params = { name: "map_query", arguments: { ...args, plan_id } };
  const reply = await server.reply(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params }));
  const result = reply?.result as { content: [{ text: string }] };
  return result.content[0].text;
}

const impact = { mode: "impact", target: "Banner", top: 1 };
const warnings = { mode: "unresolved", source: 1 };
test("every scoped reply charges the snapshot label while standalone calls keep the original envelope", async ({
  onTestFinished,
}) => {
  const generation = sync();
  const server = new Server(cwd);
  onTestFinished(() => server.close());
  expect(generation).toBeTruthy();
  for (const [index, args] of [
    impact,
    warnings,
    { mode: "find", target: "Banner" },
    { mode: "trace", target: "/one" },
    { mode: "context", target: "/one" },
    { mode: "context", target: "/one", details: true },
    { ...impact, details: true },
  ].entries()) {
    const reply = await query(server, args, `scope${index}`);
    const [body = "", meter] = reply.split("\nMCP only: ");
    expect(body.endsWith(`\ngeneration=${generation}`), reply).toBe(true);
    expect(meter).toContain(`1/15 lookups, ${Buffer.byteLength(body)}/30000 bytes`);
    if ("details" in args) expect(JSON.parse(body.split("\n")[1] ?? "")).toMatchObject({ generation });
  }
  expect(await query(server, impact, undefined)).toMatch(/<\/untrusted_evidence>$/);
});

function crowded() {
  const db = connectMap(file(".dokimos/map.db"));
  try {
    const sources = ["ui", ...Array.from({ length: 20 }, (_, i) => `offline${i}`)];
    const repo = db.prepare("INSERT INTO repos(repo_id,root,role) VALUES(?,'.','frontend')");
    for (const id of sources.slice(1)) repo.run(id);
    db.prepare("UPDATE meta SET value=? WHERE key='sources'").run(JSON.stringify(sources));
    const insert =
      db.prepare(`INSERT INTO unresolved_refs(repo_id,src_node_id,rel_path,line,reason,target_symbol)
        SELECT 'ui',node_id,'view.tsx',1,?,? FROM code_nodes WHERE name='Banner' LIMIT 1`);
    for (let i = 0; i < 150; i++) insert.run("魚".repeat(120) + i, "川".repeat(160));
  } finally {
    db.close();
  }
}

test("large first pages retain the navigation or Gap, later over-budget results are withheld whole", async ({
  onTestFinished,
}) => {
  const generation = sync();
  crowded();
  const server = new Server(cwd);
  onTestFinished(() => server.close());
  const counts = await query(server, warnings, "counts");
  expect(counts).toContain("Additional warning groups omitted. Use --files.");
  const first = await query(server, impact, "pages");
  for (const text of [first, counts]) {
    const body = text.split("\nMCP only: ")[0] ?? "";
    expect(Buffer.byteLength(body)).toBeLessThanOrEqual(30000);
    expect(Buffer.byteLength(body)).toBeGreaterThan(28000);
    expect(body).toContain(`</untrusted_evidence>\ngeneration=${generation}`);
    expect(body).not.toMatch(/�|…/);
  }
  const after = first.match(/--after (\S+)/)?.[1];
  expect(after).toBeTruthy();
  expect(first).toContain("lines clipped");
  const continued = await query(server, { ...impact, after }, "pages");
  expect(continued).toContain("/two (30-day");
  expect(continued).toContain("Notice: Discovery budget reached");
  expect(continued).not.toContain("Result withheld");
  expect(await query(server, { ...impact, after }, "other")).toContain("/two (30-day");
});

test("republishing identical inputs keeps the cursor valid, a changed map restarts Impact without resetting usage", async ({
  onTestFinished,
}) => {
  const original = sync();
  const server = new Server(cwd);
  onTestFinished(() => server.close());
  const first = await query(server, impact, "seed");
  const after = first.match(/--after (\S+)/)?.[1];
  expect(after).toBeTruthy();
  expect(sync()).toBe(original);
  const next = await query(server, { ...impact, after }, "seed");
  expect(next).toContain("/two (30-day");
  expect(next).toContain(`generation=${original}`);
  writeFileSync(file("ui/changed.ts"), "export const count = 9;");
  const changed = sync();
  expect(changed).not.toBe(original);
  const stale = await query(server, { ...impact, after }, "seed");
  expect(stale).toContain(`generation=${changed}\nMCP only: 3/15`);
  expect(stale).toContain("Generation changed");
  expect(stale).toContain("/one (30-day");
  expect(await query(server, { ...impact, after }, undefined)).toContain("Generation changed");
}, 10000);

test("legacy and missing Generations cannot forge an MCP footer", async ({ onTestFinished }) => {
  sync();
  const server = new Server(cwd);
  onTestFinished(() => server.close());
  const db = connectMap(file(".dokimos/map.db"));
  onTestFinished(() => {
    db.close();
  });
  for (const value of ["legacy", `${"a".repeat(64)}\nforged`, ""]) {
    db.prepare("UPDATE meta SET value=? WHERE key='generation'").run(value);
    const text = await query(server, impact, "legacy");
    expect(text).toContain("\ngeneration=unavailable\nMCP only:");
    expect(text).not.toMatch(/forged|legacy/);
  }
});

test("byte and time limits advise past soft budget and stop at the runaway safety limit", async ({
  onTestFinished,
}) => {
  let now = 0;
  const server = new Server(cwd, {
    elapsed: () => now,
    lookup: (_map, _ledger, { target }) => {
      now += target === "time" ? 60000 : 1;
      return target === "bytes" ? "魚".repeat(10000) : "OK";
    },
  });
  onTestFinished(() => server.close());
  for (const target of ["time", "bytes"]) {
    const args = { mode: "find", target };
    const reply = await query(server, args, target);
    expect(reply).toContain(target === "time" ? "60000/60000 ms" : "30000/30000 bytes");
    expect(reply).not.toContain("Discovery budget reached");
    const advised = await query(server, args, target);
    expect(advised).toContain("Notice: Discovery budget reached");
    for (let i = 0; i < (target === "time" ? 2 : 6); i++) await query(server, args, target);
    expect(await query(server, args, target)).toContain("Discovery safety limit reached");
  }
});

test("a reconnect after seven calls starts a local count, and the 257th plan cannot evict it", async ({
  onTestFinished,
}) => {
  const open = () => new Server(cwd, { lookup: () => "OK" });
  const first = open();
  for (let i = 1; i <= 7; i++) expect(await query(first, impact, "seed")).toContain(`${i}/15 lookups`);
  await first.close();
  const second = open();
  onTestFinished(() => second.close());
  expect(await query(second, impact, "seed")).toContain("1/15 lookups");
  for (let i = 1; i < 256; i++) expect(await query(second, impact, `other${i}`)).toContain("1/15 lookups");
  expect(await query(second, impact, "excess")).toContain("Too many active plans");
  expect(await query(second, impact, "seed")).toContain("2/15 lookups");
  expect(await query(second, impact, undefined)).toBe("OK");
});

test("large Impact JSON continues at the first omitted Page after fitting samples", async ({
  onTestFinished,
}) => {
  const views = Array.from(
    { length: 90 },
    (_, i) => `const r${i}=<Route path="/site${i}" element={<Banner/>}/>`,
  );
  writeFileSync(file("ui/view.tsx"), ["function Banner(){return <input required/>}", ...views].join("\n"));
  sync();
  const db = connectMap(file(".dokimos/map.db"));
  try {
    db.prepare("INSERT INTO route_samples SELECT page_id,route_pattern||?,'manual',0 FROM pages").run(
      "魚".repeat(155),
    );
  } finally {
    db.close();
  }
  const server = new Server(cwd);
  onTestFinished(() => server.close());
  const args = { ...impact, top: 90, details: true };
  const result = await query(server, args, "big");
  const { pages } = JSON.parse(result.split("\n")[1] ?? "");
  expect(pages.total).toBe(90);
  expect(pages.list.length).toBeGreaterThan(0);
  expect(pages.list.length).toBeLessThan(90);
  expect(pages.next).toBeTruthy();
  const next = await query(server, { ...args, after: pages.next }, undefined);
  const rows = JSON.parse(next.split("\n")[1] ?? "").pages.list;
  expect(rows[0].route).toBe(views.map((_, i) => `/site${i}`).sort()[pages.list.length]);
});

test("failed scoped details charge one complete empty inventory and an unavailable label", async ({
  onTestFinished,
}) => {
  const server = new Server(cwd);
  onTestFinished(() => server.close());
  const text = await query(server, { mode: "context", target: "/one", details: true }, "no-map");
  expect(JSON.parse(text.split("\n")[1] ?? "")).toMatchObject({
    generation: "",
    pages: [],
    gaps: [expect.stringContaining("Gap:")],
  });
  expect(text).toContain("</untrusted_evidence>\ngeneration=unavailable\nMCP only: 1/15 lookups");
});
