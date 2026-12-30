import { join } from "node:path";
import type * as v from "valibot";
import { safeMarkerSelector } from "../core/config.ts";
import type { act } from "../core/models.ts";
import { type Batch, exact, requireAdmission, type State, selected } from "../core/report/index.ts";
import { openDatabase } from "./_open.ts";
import { mappedRoute, pageId } from "./navigation.ts";

type Visit = NonNullable<Batch["visit"]>;
const param = /:[a-zA-Z_][\w-]*/;
function example(workspace: string, v: Visit, target: string) {
  const db = openDatabase(join(workspace, ".dokimos/map.db"), true);
  try {
    const route = v.live.route,
      sample = route.replace(param, String(v.example));
    const saved = Number(db.prepare("SELECT value FROM meta WHERE key='saved_ms'").pluck().get());
    if (!saved || mappedRoute(db, target) !== route || mappedRoute(db, sample) !== route) return;
    const rows = db
      .prepare(`SELECT frame_chain FROM pages JOIN page_nodes USING(page_id) JOIN route_samples USING(page_id)
    WHERE route_pattern=? AND sample_path=? AND (
    (source='playwright' AND updated_ms=?) OR (source='browser' AND EXISTS (
     SELECT 1 FROM indexed_files,json_each(module_json) AS seed
      WHERE module_json LIKE '[%' AND json_extract(seed.value,'$[0]')=sample_path
      AND json_type(seed.value,'$[1]') IN ('text','array')))) LIMIT 2`)
      .pluck()
      .all(route, sample, saved);
    if (rows.length === 1 && rows[0] === v.frame) return saved;
  } finally {
    db.close();
  }
}
export function knownPage(workspace: string, path: string, route: string) {
  let db: ReturnType<typeof openDatabase> | undefined;
  try {
    db = openDatabase(join(workspace, ".dokimos/map.db"), true);
    return !!(pageId(db, mappedRoute(db, path)) || pageId(db, route));
  } catch {
    return false;
  } finally {
    db?.close();
  }
}
function check(v: Visit, path: string, cmd: v.InferOutput<typeof act>) {
  const [go, wait, read] = cmd.steps;
  requireAdmission(
    cmd.screenshot &&
      !cmd.burst &&
      cmd.steps.length === 3 &&
      !cmd.steps.some((s) => s.scope || s.save_as) &&
      go?.op === "goto" &&
      go.target === path &&
      wait?.op === "wait" &&
      wait.target === `css:${v.live.ready[0]}` &&
      read?.op === "check" &&
      read.target === `css:${v.selector}` &&
      read.value === `text=${v.number}`,
    "Use the exact goto, wait and check for the visit.",
  );
}
export function visit(s: State, b: Batch, workspace: string, cmd?: v.InferOutput<typeof act>) {
  const v = b.visit;
  if (!v) return;
  const d = exact(s, b).decision,
    c = selected(s.start, b.case);
  const { live, number } = v,
    { route, prepare: change } = live;
  const path = route.replace(param, String(number));
  requireAdmission(
    c.intent === "CHECK BEHAVIOR" &&
      c.pages.length === 1 &&
      c.pages[0] === route &&
      d.rule === "Prerequisite" &&
      d.source === "User this run" &&
      d.expected === `Open ${path}` &&
      !d.live &&
      !b.snapshot_id &&
      !b.row &&
      !b.frame,
    "Review one explicitly authorized visit.",
  );
  requireAdmission(
    /^([/][\w-]+)*\/:[a-zA-Z_][\w-]*([/][\w-]+)*$/.test(route) &&
      (typeof number === "string" || number <= 999999999) &&
      (typeof v.example === "string" || v.example <= 999999999) &&
      path.startsWith(`${new URL(b.environment).pathname.replace(/\/$/, "")}/`) &&
      !live.identity &&
      !change &&
      (!live.release || live.release[1] === b.revision) &&
      !!v.frame === !!live.frame_origin &&
      (!v.frame || safeMarkerSelector.test(v.frame)),
    "Verify visit route, frame and release.",
  );
  current(workspace, v, path);
  if (cmd) check(v, path, cmd);
}
function current(workspace: string, v: Visit, path: string) {
  let generation: number | undefined;
  try {
    generation = example(workspace, v, path);
  } catch {
    generation = undefined;
  }
  requireAdmission(
    generation && (!v.generation || generation === v.generation),
    "Use a current Playwright visit example.",
  );
  v.generation = generation;
}
