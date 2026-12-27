import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { afterEach, beforeEach, expect, test } from "vitest";
import { locator } from "../src/core/models.ts";
import { connectMap, snapshot, write } from "../src/store/db.ts";
import * as nav from "../src/store/navigation.ts";

let dir: string, path: string, db: ReturnType<typeof connectMap>;
beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "dokimos-nav-"));
  path = join(dir, "map.db");
  db = connectMap(path);
});
afterEach(() => {
  db.close();
  rmSync(dir, { recursive: true, force: true });
});

test("visits share one Page, keep the latest two browser paths and discard query strings", () => {
  const id = nav.ensurePage(db, "/items/:id");
  expect(nav.ensurePage(db, "/items/:item/")).toBe(id);
  for (let n = 1; n <= 5; n++)
    expect(nav.locate(db, `https://example.test/items/${n}?token=private`, () => n)).toEqual([
      "/items/:id",
      id,
    ]);
  expect(nav.listRouteSamples(db, "/items/:id", 5)).toEqual(["/items/5", "/items/4"]);
});

function declare(...patterns: string[]) {
  db.exec(`INSERT OR IGNORE INTO repos(repo_id,root,role) VALUES('web','.','frontend');
   INSERT OR IGNORE INTO indexed_files VALUES('web','a.ts','hash','ts',1,NULL);
   INSERT OR IGNORE INTO code_nodes VALUES(1,'web','a.ts','component','Editor','save',1,NULL)`);
  const save = db.prepare("INSERT INTO page_nodes VALUES(?,1)");
  for (const route of patterns) save.run(nav.ensurePage(db, route));
}

test("prefer fixed and optional declarations and decline competing patterns", () => {
  declare("/step/:step", "/step/1", "/area/:zone/2", "/area/1/:record", "/step/:file?/*");
  expect(nav.locate(db, "/step/1")[0]).toBe("/step/1");
  expect(nav.locate(db, "/step/alpha")[0]).toBe("/step/:id");
  expect(nav.mappedRoute(db, "/step/:file?/*")).toBe("/step/:file?/*");
  expect(nav.locate(db, "/area/1/2")).toEqual([null, 0]);
  expect(nav.mappedRoute(db, "/STEP/ALPHA", { ignoreCase: true })).toBe("/step/:id");
  expect(nav.mappedRoute(db, "/step/alpha", { literalOnly: true })).toBe(null);
});

test("adopting a source seed keeps the learned identity through refresh and a stale action cannot replace it", () => {
  const id = nav.ensurePage(db, "/items");
  const seed = v.parse(locator, { page_id: id, intent: "save", test_id: "old", frame_chain: "#form" });
  const changed = { ...seed, test_id: "new" };
  nav.replaceSourceSeeds(db, { frames: new Map([[id, "#form"]]), controls: [seed] }, 0);
  expect(nav.isSource(db, seed)).toBe(true);
  expect(nav.commitLocator(db, seed, seed)).toEqual(["stored", "save"]);
  expect(nav.isSource(db, seed)).toBe(false);
  nav.replaceSourceSeeds(db, { controls: [changed] }, 1);
  expect(nav.listLocators(db, id)).toEqual([seed]);
  const other = connectMap(path);
  try {
    expect(nav.commitLocator(other, changed, seed)).toEqual(["healed", "save"]);
    const next = nav.ensurePage(db, "/other");
    expect(nav.commitLocator(db, seed, seed, [next, "#stale"])).toEqual(["unknown", "save"]);
    expect(nav.pageFrame(db, next)).toBe("");
    expect(nav.getLocator(db, id, "save")).toEqual(changed);
    expect(nav.pageFrame(db, id)).toBe("#form");
    expect(nav.commitLocator(db, changed, changed)).toEqual(["reused", "save"]);
  } finally {
    other.close();
  }
});

test("a busy map retains known Pages without delaying browser work or overwriting samples", () => {
  const id = nav.ensurePage(db, "/orders");
  const item = v.parse(locator, { page_id: id, intent: "save" });
  const second = connectMap(path);
  try {
    write(second, () => {
      expect(nav.locate(db, "/orders")).toEqual(["/orders", id]);
      expect(nav.commitLocator(db, item, null)).toEqual([null, null]);
      expect(nav.listRouteSamples(db, "/orders")).toEqual([]);
    });
    expect(db.pragma("busy_timeout", { simple: true })).toBe(5000);
    expect(nav.commitLocator(db, item, null)).toEqual(["stored", "save"]);
  } finally {
    second.close();
  }
});

test("a regression flag stays on the current identity across repairs and the audit counts it once", () => {
  const item = v.parse(locator, { page_id: nav.ensurePage(db, "/items"), intent: "save", test_id: "a" });
  nav.commitLocator(db, item, null);
  const repaired = { ...item, test_id: "b" };
  nav.commitLocator(db, repaired, item);
  nav.markRegressed(db, item);
  expect(nav.canRepair(db, repaired)).toBe(true);
  nav.markRegressed(db, repaired);
  nav.recordHeal(db, { ...repaired, test_id: "c" });
  expect(nav.canRepair(db, repaired)).toBe(false);
  expect(snapshot(path, { seconds: 0.25 })).toEqual({
    rows: [{ files: 0, pages: 0, controls: 1, hits: 1, repairs: 2, a11y_regressed: 1 }],
  });
  db.exec("UPDATE locator_cache SET hit_count=-1");
  expect(snapshot(path).gap).toMatch(/inventory/);
});

test("refresh removes only unused source evidence and keeps browser visits and cited Pages", () => {
  const removed = nav.ensurePage(db, "/unused");
  const kept = nav.ensurePage(db, "/orders");
  const cited = nav.ensurePage(db, "/cited");
  const seed = v.parse(locator, { page_id: removed, intent: "save", aria_role: "button", aria_name: "Save" });
  nav.replaceSourceSeeds(
    db,
    {
      frames: new Map([[removed, "#app"]]),
      controls: [seed],
      samples: new Map([
        ["/orders", "/orders"],
        ["/unused", "/unused"],
      ]),
      handlers: new Map([[removed, { save: "onSave" }]]),
      tests: new Map([
        [
          removed,
          [
            ["order.spec.ts", "Save order"],
            ["order.spec.ts", "x".repeat(460)],
          ],
        ],
      ]),
    },
    1,
  );
  expect(nav.pageMemories(db, "/unused")).toEqual([
    ["/unused", "frame:#app", "save source role:button:Save onSave"],
    false,
  ]);
  expect(nav.existingTests(db, removed)).toEqual([2, [["order.spec.ts", "Save order"]]]);
  expect(nav.unlistedTests(db, removed)).toHaveLength(1);
  nav.locate(db, "/orders");
  nav.replaceSourceSeeds(db, {}, 2);
  nav.refreshPages(db, ["/cited"]);
  expect(nav.listLocators(db, removed)).toEqual([]);
  expect(nav.mappedRoute(db, "/unused", { literalOnly: true })).toBeNull();
  expect(nav.ensurePage(db, "/orders")).toBe(kept);
  expect(nav.ensurePage(db, "/cited")).toBe(cited);
});

test("Page hints withhold sensitive browser names and remove old handlers when the control identity changes", () => {
  const [route, id] = nav.locate(db, "/items/42?key=secret");
  const control = v.parse(locator, { page_id: id, intent: "save", aria_role: "button", aria_name: "Save" });
  nav.replaceSourceSeeds(db, { controls: [control], handlers: new Map([[id, { save: "saveOrder" }]]) }, 1);
  const changed = { ...control, aria_name: "password=secret" };
  nav.commitLocator(db, changed, control);
  expect(nav.pageHints(db, id, route ?? "", "", "https://example.test")).toEqual([
    ["https://example.test/items/42"],
    ["save browser role:button:[withheld]"],
    0,
  ]);
});

test("refresh keeps a flagged source identity even before the first successful action", () => {
  const id = nav.ensurePage(db, "/cart");
  const seed = v.parse(locator, { page_id: id, intent: "save", test_id: "old", frame_chain: "#form" });
  nav.replaceSourceSeeds(db, { frames: new Map([[id, "#form"]]), controls: [seed] }, 0);
  nav.markRegressed(db, seed);
  nav.replaceSourceSeeds(db, { controls: [{ ...seed, test_id: "new" }] }, 1);
  expect(nav.getLocator(db, id, "save")).toEqual(seed);
  expect(nav.canRepair(db, seed)).toBe(false);
  expect(nav.pageFrame(db, id)).toBe("#form");
});

test("store masked test titles before dividing previews and overflow", () => {
  const page = nav.ensurePage(db, "/orders");
  const placeholder = "example".repeat(4);
  const secret = `Authorization: Bearer ${placeholder}`;
  const long = "Show an order ".repeat(36);
  nav.replaceSourceSeeds(
    db,
    {
      tests: new Map([
        [
          page,
          [
            ["a.spec.ts", secret],
            ["b.spec.ts", long + secret],
          ],
        ],
      ]),
    },
    1,
  );
  const [count, preview] = nav.existingTests(db, page);
  const overflow = nav.unlistedTests(db, page);
  expect(count).toBe(2);
  for (const group of [preview, overflow]) {
    expect(group).toHaveLength(1);
    expect(group[0]?.[1]).not.toContain(placeholder);
  }
});

test("a negative sample limit cannot disable the lookup bound", () => {
  expect(() => nav.listRouteSamples(db, "/orders", -1)).toThrow(/page size/);
});
