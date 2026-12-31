import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { afterEach, beforeEach, expect, test } from "vitest";
import { type Locator, locator } from "../src/core/models.ts";
import { connectMap, write } from "../src/store/db.ts";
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

const ensure = (d: typeof db, pattern: string) => nav.pageWriter(d)(pattern);
const save = (
  d: typeof db,
  url: string,
  anchor: Locator | null,
  cached: Locator | null,
  frame?: [number, string],
) => nav.rememberControl(d, nav.visit(d, url), { anchor, cached, frame })();
const samples = (d: typeof db, route: string, limit = 0) =>
  nav.pageHints(d, nav.pageId(d, route), route, "", "", limit)[0];

test("visits share one Page, keep the latest two browser paths and discard query strings", () => {
  const id = ensure(db, "/items/:id");
  expect(ensure(db, "/items/:item/")).toBe(id);
  for (let n = 1; n <= 5; n++)
    expect(nav.locate(db, `https://example.test/items/${n}?token=private`, () => n)).toEqual([
      "/items/:id",
      id,
    ]);
  expect(samples(db, "/items/:id", 5)).toEqual(["/items/5", "/items/4"]);
});

function declare(...patterns: string[]) {
  db.exec(`INSERT OR IGNORE INTO repos(repo_id,root,role) VALUES('web','.','frontend');
   INSERT OR IGNORE INTO indexed_files(repo_id,rel_path,blake3_hash,lang,last_synced_ms,module_json) VALUES('web','a.ts','hash','ts',1,NULL);
   INSERT OR IGNORE INTO code_nodes VALUES(1,1,'component','Editor','save',1,NULL)`);
  const insert = db.prepare("INSERT INTO page_nodes VALUES(?,1)");
  for (const route of patterns) insert.run(ensure(db, route));
}

test("absolute browser URLs preserve declared view variants without learning private query data", () => {
  declare("/reports/2026", "/reports/:id", "/reports/2026?view=month", "/reports/2026#week");
  for (const suffix of ["", "?view=month", "#week"]) {
    expect(nav.mappedRoute(db, `https://app.test/reports/2026${suffix}`)).toBe(`/reports/2026${suffix}`);
  }
  expect(nav.mappedRoute(db, "https://app.test/reports/2026?token=secret")).toBe("/reports/2026");
});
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
  const id = ensure(db, "/items");
  const seed = v.parse(locator, { page_id: id, intent: "save", test_id: "old", frame_chain: "#form" });
  const changed = { ...seed, test_id: "new" };
  nav.replaceSourceSeeds(db, { frames: new Map([[id, "#form"]]), controls: [seed] }, 0);
  expect(nav.isSource(db, seed)).toBe(true);
  expect(save(db, "/items", seed, seed)).toEqual(["stored", "save"]);
  expect(nav.isSource(db, seed)).toBe(false);
  nav.replaceSourceSeeds(db, { controls: [changed] }, 1);
  expect(nav.getLocator(db, id, "save")).toEqual(seed);
  expect(nav.intentNames(db, id)).toEqual(["save"]);
  const other = connectMap(path);
  try {
    const stale = nav.rememberControl(db, nav.visit(db, "/items"), {
      anchor: seed,
      cached: seed,
      frame: [id, "#stale"],
    });
    expect(save(other, "/items", changed, seed)).toEqual(["healed", "save"]);
    expect(stale()).toEqual(["unknown", "save"]);
    expect(nav.getLocator(db, id, "save")).toEqual(changed);
    expect(nav.pageFrame(db, id)).toBe("#form");
    expect(save(db, "/items", changed, changed)).toEqual(["reused", "save"]);
  } finally {
    other.close();
  }
});

test("a busy map retains known Pages without delaying browser work or overwriting samples", () => {
  const id = ensure(db, "/orders");
  const item = v.parse(locator, { page_id: id, intent: "save" });
  const second = connectMap(path);
  try {
    const pending = nav.rememberControl(db, nav.visit(db, "/orders"), { anchor: item, cached: null });
    write(second, () => {
      expect(nav.locate(db, "/orders")).toEqual(["/orders", id]);
      expect(pending()).toBeUndefined();
      expect(samples(db, "/orders")).toEqual([]);
    });
    expect(db.pragma("busy_timeout", { simple: true })).toBe(5000);
    expect(pending()).toEqual(["stored", "save"]);
  } finally {
    second.close();
  }
});

test("a regression flag stays on the current identity across repairs", () => {
  const item = v.parse(locator, { page_id: ensure(db, "/items"), intent: "save", test_id: "a" });
  save(db, "/items", item, null);
  const repaired = { ...item, test_id: "b" };
  save(db, "/items", repaired, item);
  nav.markRegressed(db, item);
  expect(nav.canRepair(db, repaired)).toBe(true);
  nav.markRegressed(db, repaired);
  save(db, "/items", { ...repaired, test_id: "c" }, repaired);
  expect(nav.canRepair(db, repaired)).toBe(false);
  expect(db.prepare("SELECT hit_count,a11y_regressed FROM page_locators").all()).toEqual([
    { hit_count: 2, a11y_regressed: 1 },
  ]);
});

test("refresh removes only unused source evidence and keeps browser visits and cited Pages", () => {
  const removed = ensure(db, "/unused");
  const kept = ensure(db, "/orders");
  const cited = ensure(db, "/cited");
  const seed = v.parse(locator, { page_id: removed, intent: "save", aria_role: "button", aria_name: "Save" });
  nav.replaceSourceSeeds(
    db,
    {
      frames: new Map([[removed, "#app"]]),
      controls: [{ ...seed, handler: "onSave" }],
      samples: new Map([
        ["/orders", kept],
        ["/unused", removed],
      ]),
    },
    1,
  );
  expect(nav.pageMemories(db, "/unused")).toEqual([
    ["/unused", "frame:#app", "save source role:button:Save onSave"],
    false,
  ]);
  nav.locate(db, "/orders");
  nav.replaceSourceSeeds(db, {}, 2);
  nav.refreshPages(db, ["/cited"]);
  expect(nav.intentNames(db, removed)).toEqual([]);
  expect(nav.mappedRoute(db, "/unused", { literalOnly: true })).toBeNull();
  expect(ensure(db, "/orders")).toBe(kept);
  expect(ensure(db, "/cited")).toBe(cited);
});

test("Page hints withhold sensitive browser names and remove old handlers when the control identity changes", () => {
  const [route, id] = nav.locate(db, "/items/42?key=secret");
  const control = v.parse(locator, { page_id: id, intent: "save", aria_role: "button", aria_name: "Save" });
  nav.replaceSourceSeeds(db, { controls: [{ ...control, handler: "saveOrder" }] }, 1);
  const changed = { ...control, aria_name: "password=secret" };
  save(db, "/items/42", changed, control);
  expect(nav.pageHints(db, id, route ?? "", "", "https://example.test")).toEqual([
    ["https://example.test/items/42"],
    ["save browser role:button:[withheld]"],
    0,
  ]);
});

test("refresh keeps a flagged source identity even before the first successful action", () => {
  const id = ensure(db, "/cart");
  const seed = v.parse(locator, { page_id: id, intent: "save", test_id: "old", frame_chain: "#form" });
  nav.replaceSourceSeeds(db, { frames: new Map([[id, "#form"]]), controls: [seed] }, 0);
  nav.markRegressed(db, seed);
  nav.replaceSourceSeeds(db, { controls: [{ ...seed, test_id: "new" }] }, 1);
  expect(nav.getLocator(db, id, "save")).toEqual(seed);
  expect(nav.canRepair(db, seed)).toBe(false);
  expect(nav.pageFrame(db, id)).toBe("#form");
});

test("a negative sample limit cannot disable the lookup bound", () => {
  expect(() => nav.pageHints(db, 0, "/orders", "", "", -1)).toThrow(/page size/);
});

test("a second connection cannot move an Intent Locator during the wait", () => {
  const page_id = ensure(db, "/items");
  const saved = v.parse(locator, { page_id, intent: "save", area: "main", test_id: "submit" });
  const other = connectMap(path);
  try {
    save(other, "/items", saved, null);
    const moved = { ...saved, area: "dialog" };
    expect(save(db, "/items", moved, null)).toEqual(["unknown", "save"]);
    expect(save(db, "/items", moved, saved)).toEqual(["unknown", "save"]);
    expect(nav.getLocator(db, page_id, "save")).toEqual(saved);
  } finally {
    other.close();
  }
});

test("older recorded evidence learns the area without losing its journey", () => {
  const item = v.parse(locator, {
    page_id: ensure(db, "/edit"),
    intent: ":observed:save",
    aria_name: "Save",
  });
  const loc = nav.visit(db, "/edit");
  expect(nav.rememberEvidence(db, loc, item)).toBe(true);
  const located = { ...item, area: "main" };
  expect(nav.rememberEvidence(db, loc, located)).toBe(true);
  expect(nav.getLocator(db, item.page_id, item.intent)).toEqual(located);
  expect(nav.rememberEvidence(db, loc, { ...item, area: "dialog" })).toBeNull();
});

test("automatic learning cannot replace a different old button before its first exact match", () => {
  const old = v.parse(locator, {
    page_id: ensure(db, "/orders"),
    intent: "button_save",
    test_id: "save-order",
  });
  save(db, "/orders", old, null);
  expect(save(db, "/orders", { ...old, test_id: "save-popup", area: "popup" }, null)).toEqual([
    "unknown",
    old.intent,
  ]);
  expect(nav.getLocator(db, old.page_id, old.intent)).toEqual(old);
});

test("first learning never overwrites a conflicting seed published while an action was running", () => {
  const visit = nav.visit(db, "/orders/42");
  expect(visit[1]).toBe(0);
  const anchor = v.parse(locator, { page_id: visit[1], intent: "save", test_id: "live" });
  const pending = nav.rememberControl(db, visit, { anchor, cached: null });
  const other = connectMap(path);
  try {
    const page_id = ensure(other, "/orders/:id");
    const seed = { ...anchor, page_id, test_id: "updated" };
    nav.replaceSourceSeeds(other, { controls: [seed] }, 1);
    expect(pending()).toEqual(["unknown", "save"]);
    expect(nav.getLocator(db, page_id, "save")).toEqual(seed);
    expect(nav.isSource(db, seed)).toBe(true);
    expect(samples(db, "/orders/:id")).toEqual([]);
  } finally {
    other.close();
  }
});

test("a new fixed declaration cannot redirect pending learning to another Page", () => {
  const visit = nav.visit(db, "/orders/42");
  const anchor = v.parse(locator, { page_id: visit[1], intent: "save", test_id: "live" });
  const pending = nav.rememberControl(db, visit, { anchor, cached: null });
  declare("/orders/42");
  expect(pending()).toEqual(["unknown", "save"]);
  expect(nav.pageId(db, "/orders/:id")).toBe(0);
  expect(nav.intentNames(db, nav.pageId(db, "/orders/42"))).toEqual([]);
});

test("a browser partition cannot leak controls, frame chains or paths to a different role or build", () => {
  const id = ensure(db, "/settings");
  const anchor = v.parse(locator, { page_id: id, intent: "open", test_id: "admin" });
  nav.navigationScope(db, "admin", "r1", true);
  save(db, "https://app.test/settings", anchor, null, [id, "#inner"]);
  expect(nav.getLocator(db, id, "open")).toEqual(anchor);
  expect(nav.pageFrame(db, id)).toBe("#inner");
  expect(samples(db, "/settings")).toEqual(["/settings"]);
  for (const [owner, build] of [
    ["reader", "r1"],
    ["admin", "r2"],
    ["", ""],
  ] as const) {
    nav.navigationScope(db, owner, build, true);
    expect(nav.intentNames(db, id)).toEqual([]);
    expect(nav.getLocator(db, id, "open")).toBeUndefined();
    expect(nav.pageMemories(db, "/settings")[0]).toEqual([]);
    save(db, "https://app.test/settings", { ...anchor, test_id: "other" }, null);
  }
  nav.navigationScope(db, "admin", "r1", true);
  expect(nav.getLocator(db, id, "open")).toEqual(anchor);
});

test("only the reviewed build can replace its cache and old writers cannot contaminate it", () => {
  const id = ensure(db, "/settings");
  const other = connectMap(path);
  try {
    const url = "https://app.test/settings";
    const anchor = v.parse(locator, { page_id: id, intent: "old", test_id: "admin" });
    nav.navigationScope(db, "admin", "r1", true);
    save(db, url, anchor, null, [id, "#inner"]);
    const later = nav.rememberControl(db, nav.visit(db, url), {
      anchor: { ...anchor, intent: "pending" },
      cached: null,
    });
    nav.navigationScope(other, "admin", "r2", true, () => false);
    nav.navigationScope(other, "reader", "r2", true, () => true);
    expect(nav.getLocator(db, id, "old")).toEqual(anchor);
    nav.navigationScope(other, "admin", "r2", true, () => true);
    expect(nav.pageMemories(other, "/settings")[0]).toEqual([]);
    save(other, url, { ...anchor, intent: "current" }, null);
    later();
    expect(nav.intentNames(other, id)).toEqual(["current"]);
    expect(nav.intentNames(db, id)).toEqual([]);
  } finally {
    other.close();
  }
});
