import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectLedger } from "../src/store/db.ts";
import { readUsage } from "../src/store/usage.ts";
import { lookupMap } from "../src/surface/map-lookup.ts";

let dir: string, map: string, ledger: string, web: string;
beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "lookup-knowledge-"));
  web = join(dir, "web");
  mkdirSync(web);
  map = join(dir, "map.db");
  ledger = join(dir, "ledger.db");
  connectLedger(ledger).close();
});
afterEach(() => rmSync(dir, { recursive: true, force: true }));

function signals(count: number) {
  writeFileSync(
    join(web, "main.tsx"),
    `
   import {SidePanel} from "./panel";
   function Signals(){
     const enabled=readSetting("site.panels")
     return <main>{enabled && <SidePanel/>}</main>
   }
   function Settings(){writeSetting("site.panels", allowed)}
   const main=<Route path="/signals" element={<Signals/>}/>
   const config=<Route path="/settings" element={<Settings/>}/>
 `,
  );
  writeFileSync(
    join(web, "panel.tsx"),
    `export function SidePanel(){fetch("/api/details");return <span>{selected.label}</span>}`,
  );
  for (let i = 0; i < count; i++) {
    const noise = Array.from({ length: 10 }, (_, j) => `export function Feature${i}Part${j}(){return null;}`);
    writeFileSync(join(web, `noise${i}.tsx`), noise.join("\n"));
  }
  syncMap(map, [{ root: web, id: "web", role: "frontend" }]);
}

test("knowledge replay keeps a focused trace local despite 1,000 unrelated definitions", () => {
  signals(100);
  const queries = [
    { mode: "trace", target: "/signals", focus: "SidePanel", max_nodes: 100 },
    { mode: "find", target: "side panel when clicking on a signal", max_nodes: 100 },
    { mode: "impact", target: "SidePanel" },
    { mode: "context", target: "web:panel.tsx" },
  ] as const;
  for (const query of queries) {
    const answer = lookupMap(map, ledger, query);
    expect(answer).toContain("/signals");
    expect(answer).toContain("SidePanel");
    expect(answer).not.toMatch(/Feature\d+Part|node limit|deadline/);
    if (query.mode === "trace" || query.mode === "find") {
      expect(answer).toContain("reads site.panels");
      expect(answer).toContain("writes site.panels");
      expect(answer).toContain("displays selected.label");
      expect(answer).toContain("/settings");
    }
  }
  const summary = readUsage(join(dir, "usage.json"));
  for (const { mode } of queries) expect(summary?.workspace[`cli/${mode}/ok`]?.max_ms).toBeGreaterThan(0);
});

test("a shared component suggests related Pages without moving unrelated rules across Pages", () => {
  const run = (count: number) => {
    const extra = Array.from(
      { length: count },
      (_, i) => `const extra${i}=<Route path="/other${i}" element={<Banner/>}/>;`,
    ).join("\n");
    writeFileSync(
      join(web, "related.tsx"),
      `
  function Banner(){return <span>{title}</span>}
  function Checkout(){return <><Banner/><input name="seats" required/></>}
  function Info(){return <input name="visitors" required/>}
  const shop=<Route path="/shop" element={<Checkout/>}/>
  const info=<Route path="/info" element={<Info/>}/>
  ${extra}`,
    );
    syncMap(map, [{ root: web, id: "web", role: "frontend" }]);
  };
  run(1);
  const hit = lookupMap(map, ledger, { mode: "impact", target: "/shop" });
  expect(hit).toMatch(/^\/other0 .*shared .*Banner/m);
  const byFile = lookupMap(map, ledger, { mode: "context", target: "web:related.tsx", inventory: true });
  const data = JSON.parse(byFile.split("\n")[1] ?? "");
  const info = data.pages.find((p: { route: string }) => p.route === "/info");
  expect(info.views).toEqual(["Info"]);
  expect(info.obligations.map((o: { text: string }) => o.text)).toEqual(["visitors required"]);
  run(4);
  const capped = lookupMap(map, ledger, { mode: "impact", target: "/shop" });
  expect(capped).toContain("Gap: shared dependency with at least 5 consumers");
  expect(capped).not.toContain("/other0");
  expect(lookupMap(map, ledger, { mode: "impact", target: "Banner" }).match(/^\/\S+/gm)).toHaveLength(5);
});

test("a setting editor must write the reader's key in the same repository and storage area", () => {
  const sibling = join(dir, "sibling");
  mkdirSync(sibling);
  writeFileSync(
    join(sibling, "duplicate.tsx"),
    `
  function Other(){localStorage.setItem("layout", otherApp)}
  const other=<Route path="/other" element={<Other/>}/>
 `,
  );
  writeFileSync(
    join(web, "app.tsx"),
    `
  function Orders(){return window.localStorage.getItem("layout")}
  function Wrong(){sessionStorage.setItem("layout", otherSession)}
  function Invoices(){localStorage.setItem("layout", width); localStorage.setItem("different",height)}
  function Export(page){page.addInitScript(()=>localStorage.setItem("layout", injected))}
  const routes=[{path:'/orders',Component:Orders},{path:'/invoices',Component:Invoices},{path:'/wrong',Component:Wrong}]
 `,
  );
  syncMap(map, [
    { root: web, id: "web", role: "frontend" },
    { root: sibling, id: "other", role: "frontend" },
  ]);
  const queries = [
    { mode: "trace", target: "/orders" },
    { mode: "context", target: "/orders" },
    { mode: "context", target: "/orders", inventory: true },
    { mode: "trace", setting: "localStorage:layout" },
  ] as const;
  for (const query of queries) {
    const answer = lookupMap(map, ledger, query);
    expect(answer).toContain("Possible editor /invoices writes layout width");
    expect(answer).not.toMatch(/otherApp|otherSession|different|injected/);
  }
});
