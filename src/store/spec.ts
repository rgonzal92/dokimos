import { join } from "node:path";
import { isDeepStrictEqual } from "node:util";
import type { Database } from "better-sqlite3";
import { captureStep, type JourneyStep } from "../core/journey.ts";
import { ensure, type Observation } from "../core/report/index.ts";
import { complete, rowLimit } from "./_bounds.ts";
import { evidence, history } from "./_history.ts";
import { verifiedSnapshot } from "./_open.ts";
import { getFinding, type Store } from "./_records.ts";
import { ledgerSchema, mapSchema } from "./_schema.ts";
import { canRepair, getLocator, isSource, pageId } from "./navigation.ts";
import { pageObjects } from "./page-objects.ts";
import { evaluateRun } from "./report.ts";
import { evidenceSource } from "./report-evidence.ts";

const missing = "Use an assessed PASS or FAIL case with its original evidence.";
const incomplete =
  "Missing or unsupported browser steps. Export needs a complete recorded journey ending in a UI Check.";
const stale = "A browser locator is missing, changed, or unverified. Review the original run.";

function source(store: Store, workspace: string, id: string, selected?: string) {
  const finding = getFinding(store, id);
  if (!finding) return { run: id, selected };
  const { ledger } = store;
  ensure(
    !ledger.prepare("SELECT 1 FROM run_events WHERE run_id=? LIMIT 1").get(id),
    "Ambiguous Run and Finding ID.",
  );
  const verified = finding.status === "VERIFIED FIXED";
  const links = complete(history(ledger, id, rowLimit + 1)).filter((x) => !!x.verified === verified);
  const reader = evidenceSource(ledger, workspace);
  for (const link of links.toReversed()) {
    const item = evidence(link, reader.read);
    if (selected && item.case !== selected) continue;
    ensure(item.verdict === (verified ? "PASS" : "FAIL"), missing);
    return { run: item.run, selected: item.case, batch: item.batch, finding: id, verdict: item.verdict };
  }
  throw new Error("No linked case with verified evidence.");
}

function recorded(o: Observation) {
  const {
    journey,
    began: { ops },
    error,
  } = o;
  const failed = error === "check_failed" && ops.at(-1) === "check";
  ensure(!o.began.binding.stability && !o.began.binding.scan, incomplete);
  ensure(!error || failed, incomplete);
  ensure(
    !o.api &&
      !o.scan &&
      journey?.length &&
      o.completed + Number(failed) === ops.length &&
      journey.length === ops.length &&
      journey.every((s, i) => s.op === ops[i]),
    incomplete,
  );
  return journey;
}

function resolve(map: Database, step: JourneyStep) {
  const { route, intent } = step;
  const anchor = intent ? getLocator(map, pageId(map, route), intent, true) : undefined;
  ensure(!intent || (anchor && !isSource(map, anchor) && canRepair(map, anchor)), stale);
  ensure(isDeepStrictEqual(captureStep(step, route, anchor), step), stale);
  return { step, anchor };
}

function proof(store: Store, workspace: string, id: string, selected?: string) {
  const { ledger, map } = store;
  const ref = source(store, workspace, id, selected);
  const { results } = evaluateRun(ledger, ref.run, workspace);
  const matches = results.filter((r) => !ref.selected || r.c.id === ref.selected);
  const result = matches[0];
  ensure(result && matches.length === 1, "Select one assessed Test Case with --case ID.");
  const verdict = ref.verdict ?? result.verdict;
  const attempt = ref.batch
    ? result.attempts.find((a) => a.assessment?.batch === ref.batch)
    : (result.confirmed ?? result.attempts.at(-1));
  ensure(attempt && verdict !== "BLOCKED" && result.assessed.get(attempt) === verdict, missing);
  ensure(
    verdict !== "FAIL" || attempt.proof.some((o) => o.error === "check_failed"),
    "The failure has no recorded failing UI Check to export.",
  );
  const journey = attempt.proof.flatMap(recorded);
  ensure(journey.at(-1)?.op === "check" && journey.length <= 200, incomplete);
  const routes = [...new Set(journey.map((s) => s.route))];
  const steps = journey.map((s) => resolve(map, s));
  const objects = [...new Set(routes.flatMap((r) => pageObjects(map, r)))];
  return { run: ref.run, finding: ref.finding, case: result.c.id, verdict, steps, objects, routes };
}

export function specEvidence(workspace: string, id: string, selected?: string) {
  const ledger = verifiedSnapshot(join(workspace, ".dokimos/ledger.db"), ledgerSchema);
  try {
    const map = verifiedSnapshot(join(workspace, ".dokimos/map.db"), mapSchema);
    try {
      return proof({ ledger, map }, workspace, id, selected);
    } finally {
      map.close();
    }
  } finally {
    ledger.close();
  }
}
