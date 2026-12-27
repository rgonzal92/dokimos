import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectLedger } from "../src/store/db.ts";
import { lookupMap } from "../src/surface/map-lookup.ts";

type Entry = { id: string; digest: string; text: string };
test.each([
  "return code === VALUE && <Panel/>",
  "return code === VALUE ? <Panel/> : null",
  "if(code === VALUE) return null; return <Panel/>",
  "switch(code){case VALUE: return <Panel/>}",
  "return <button onClick={()=>code === VALUE && setA(1)}/>",
  'return <Route path="/shop" element={code === VALUE ? <Panel/> : <Basket/>}/>',
])("changing only a hidden comparison changes the obligation digest for %s", (body) => {
  const root = mkdtempSync(join(tmpdir(), "map-hidden-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  const map = join(root, "map.db"),
    ledger = join(root, "ledger.db");
  connectLedger(ledger).close();
  function inventory(value: string): Entry[] {
    const route = body.includes("<Route") ? "" : 'const route=<Route path="/shop" element={<Checkout/>}/>';
    writeFileSync(
      join(root, "page.tsx"),
      `function Panel(){} function Basket(){}
     function Checkout({code}){${body.replace("VALUE", JSON.stringify(value))}}
     ${route}`,
    );
    syncMap(map, [{ root, id: "web", role: "frontend" }]);
    const answer = lookupMap(map, ledger, { mode: "context", target: "/shop", inventory: true });
    expect(answer).not.toContain(value);
    const page = JSON.parse(answer.split("\n")[1] ?? "").pages[0];
    return page.obligations.filter((item: Entry) => item.text.includes(" if "));
  }
  const original = inventory("A17");
  const changed = inventory("B22");
  expect(original.length).toBeGreaterThan(0);
  expect(original.map((item) => [item.id, item.text])).toEqual(changed.map((item) => [item.id, item.text]));
  for (const [index, item] of original.entries()) expect(item.digest).not.toEqual(changed[index]?.digest);
  expect(inventory("B22")).toEqual(changed);
});
