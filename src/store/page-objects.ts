import type { Database } from "better-sqlite3";
import { safeLabel } from "../core/journey.ts";
import { mappedRoute } from "./navigation.ts";

export function safePageObject(name: unknown): name is string {
  return typeof name === "string" && /^[A-Za-z_$][\w$]{0,119}$/.test(name) && safeLabel(name);
}

export function pageObjects(db: Database, route: string): string[] {
  const pattern = mappedRoute(db, route);
  if (!pattern) return [];
  const raw = db
    .prepare<[string], string>(
      "SELECT CASE WHEN length(page_objects)>4096 THEN 'oversize' WHEN json_valid(page_objects) THEN page_objects END FROM pages WHERE route_pattern=?",
    )
    .pluck()
    .get(pattern);
  if (raw === "oversize") throw new Error("Page Object hints exceed 4 KiB. Narrow the mapped scope.");
  const names: unknown = raw && JSON.parse(raw);
  return Array.isArray(names) ? names.filter(safePageObject) : [];
}
