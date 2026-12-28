import assert from "node:assert/strict";
import { fork } from "node:child_process";
import { once } from "node:events";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { syncMap } from "../src/codemap/sync.ts";
import { connectMap } from "../src/store/db.ts";

function refresh(base: string, path: string, rounds: number) {
  const root = join(base, "app");
  mkdirSync(root);
  const file = (name: string, source: string) => writeFileSync(join(root, name), source);
  for (let i = 0; i < 100; i++) file(`mod${i}.ts`, `export const v${i}=${i}`);
  file(
    "routes.tsx",
    "import {View} from './view';export const route=<Route path='/orders' element={<View/>}/>;",
  );
  file("app.ts", "import {visit} from './nav';export class App {open(page){visit(page)}}");
  file(
    "app.spec.ts",
    `import {App} from './app'; test("orders",async({page})=>{await new App().open(page);await page.getByTestId("confirm").click()})`,
  );
  const db = connectMap(path);
  try {
    for (let i = 0; i <= rounds; i++) {
      for (const key of ["file", "component", "pageObject", "full", "unchanged"]) {
        if (key === "file") file("mod0.ts", `export const v0=${i}`);
        if (key === "component")
          file(
            "view.tsx",
            `export function View(){return <button data-testid="confirm">Confirm ${i}</button>}`,
          );
        if (key === "pageObject")
          file("nav.ts", `export function visit(page){return page.goto('/orders')} // ${i}`);
        if (i === 0 && key !== "full") continue;
        const start = performance.now();
        const { parsed, reused } = syncMap(path, [{ id: "web", root, role: "frontend" }], {
          full: key === "full",
        });
        if (i) process.send?.({ key, ms: performance.now() - start, parsed, reused });
        else process.send?.("ready");
      }
    }
    assert(db.prepare("SELECT 1 FROM page_locators WHERE intent='confirm'").get());
  } finally {
    db.close();
  }
}
if (import.meta.main && process.send) {
  process.once("message", ({ base, path, rounds }) => refresh(base, path, rounds));
}

export async function stress(base: string, path: string, rounds: number, action: () => Promise<number>) {
  const db = connectMap(path);
  try {
    const result = db
      .prepare(`WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<15000)
      INSERT INTO page_locators(page_id,intent,locator_id,updated_ms)
      SELECT page_id,'extra_'||n.i,locator_id,0 FROM n,page_locators WHERE intent='apply'`)
      .run();
    assert.equal(result.changes, 15000);
  } finally {
    db.close();
  }
  const worker = fork(import.meta.filename, { timeout: 180_000 });
  const done = once(worker, "exit");
  const samples = new Map<string, number[]>();
  function add(key: string, ms: number) {
    const list = samples.get(key) ?? [];
    list.push(ms);
    samples.set(key, list);
  }
  worker.on("message", (row) => {
    if (row === "ready") return;
    assert(
      row &&
        typeof row === "object" &&
        "key" in row &&
        "parsed" in row &&
        "reused" in row &&
        "ms" in row &&
        typeof row.ms === "number",
    );
    add(`${row.key} parsed=${row.parsed} reused=${row.reused}`, row.ms);
  });
  try {
    worker.send({ base, path, rounds });
    const first = await Promise.race([once(worker, "message"), done]);
    assert.equal(first[0], "ready");
    for (let i = 0; i < rounds; i++) add("name/true", await action());
    assert.equal((await done)[0], 0);
    const map = connectMap(path);
    try {
      const hits = map.prepare("SELECT hit_count FROM page_locators WHERE intent='apply'").pluck().get();
      assert.equal(hits, rounds, "An action finished without committing its saved name");
    } finally {
      map.close();
    }
    for (const [key, list] of samples) {
      list.sort((a, b) => a - b);
      console.log(
        JSON.stringify({
          key,
          n: list.length,
          ms: [0.5, 0.95, 0.99].map((q) => list[Math.ceil(q * list.length) - 1]),
        }),
      );
    }
  } finally {
    if (worker.exitCode === null) worker.kill();
    await done;
  }
}
