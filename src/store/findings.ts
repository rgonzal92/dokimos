import { isDeepStrictEqual } from "node:util";
import { knownId } from "../core/config.ts";
import { pageRoute } from "../core/endpoints.ts";
import { complete, rowLimit } from "./_bounds.ts";
import {
  type Action,
  belongsToPage,
  type CaseEvidence,
  evidence,
  history,
  identity,
  type LoadBatch,
  saveLink,
  transition,
} from "./_history.ts";
import { getFinding, type SavedFinding, type Store } from "./_records.ts";
import { write } from "./db.ts";

export { type CaseEvidence, findingDetail, recordFailure } from "./_history.ts";
export {
  addFinding,
  listFindings,
  openFindingsForPage,
  searchFindings,
} from "./_records.ts";

type Request = Action & {
  run: string;
  environment: string;
  equivalent?: (old: CaseEvidence, check: CaseEvidence) => boolean;
};
type Source = { read: LoadBatch; loadRun: (run: string, key: string) => readonly CaseEvidence[] };
type Groups = Map<string, CaseEvidence[]>;

function original(store: Store, key: string, request: Request, read: LoadBatch) {
  const row = getFinding(store, key);
  const links = complete(history(store.ledger, key, rowLimit + 1));
  if (!row || !links.length || row.route !== links[0]?.route)
    throw new Error("Check the original Finding and Page.");
  const failures: Groups = new Map();
  let latest = 0;
  for (const link of links) {
    if (link.verified) continue;
    if (link.trigger !== request.trigger || link.dependency !== request.dependency)
      throw new Error("Check the original trigger and dependency.");
    if (
      !store.ledger
        .prepare("SELECT 1 FROM finding_pages WHERE finding_id=? AND route=? AND grouping!='uncertain'")
        .get(key, link.route)
    )
      throw new Error("Affected Page no longer matches. Check the original Finding.");
    const proof = evidence(link, read);
    if (proof.verdict !== "FAIL") throw new Error("Check the original failure evidence.");
    latest = Math.max(latest, proof.finished_ms);
    const group = failures.get(link.route) ?? [];
    group.push(proof);
    failures.set(link.route, group);
  }
  if (!failures.size) throw new Error("Original failure evidence unavailable.");
  return { row, failures, latest };
}

function configured(item: CaseEvidence) {
  return (
    item.revision_source === "config" &&
    !item.deployment &&
    item.configured_revision === item.revision &&
    !!item.build &&
    item.build !== item.revision &&
    (item.components ?? []).every((name) => item.unrecorded?.includes(name))
  );
}

function fresh(item: CaseEvidence, latest: number) {
  const proof = item.deployment;
  return (
    item.revision_source !== "config" &&
    !!proof &&
    !!proof.build &&
    proof.build !== item.revision &&
    knownId(proof.correction) &&
    proof.observed_ms >= latest &&
    proof.observed_ms <= item.started_ms
  );
}

function validRevision(item: CaseEvidence) {
  if (!knownId(item.revision) || item.revision_source === "unknown") return false;
  if (item.revision_source === "config") return configured(item);
  const names = item.components ?? [];
  const parts = item.deployment?.revisions;
  if (!parts) return names.length === 0;
  const [main] = names;
  return (
    !!main &&
    parts[main] === item.revision &&
    names.every((name) => {
      const rev = parts[name];
      return typeof rev === "string" && knownId(rev) && rev !== item.deployment?.build;
    })
  );
}

function deployedChange(old: CaseEvidence, check: CaseEvidence) {
  if (!validRevision(old) || !validRevision(check)) return false;
  const before = old.deployment?.revisions,
    after = check.deployment?.revisions;
  const components = check.components ?? [];
  const fixes = check.fix_components?.length ? check.fix_components : components;
  if (old.fix_components?.some((name) => !fixes.includes(name))) return false;
  if (
    after &&
    !fixes.every((name) => components.includes(name) && check.deployment?.linked_components?.includes(name))
  )
    return false;
  if (before && after) return fixes.some((name) => before[name] !== after[name]);
  if ((before || after) && components.length !== 1) return false;
  return old.revision !== check.revision;
}

function verifies(old: CaseEvidence, check: CaseEvidence, request: Request) {
  const [main, ...others] = old.components ?? [];
  const [primary, ...rest] = check.components ?? [];
  return (
    !old.insufficient &&
    !check.insufficient &&
    deployedChange(old, check) &&
    old.conditions === check.conditions &&
    old.checkpoint === check.checkpoint &&
    isDeepStrictEqual(old.scope, check.scope) &&
    old.environment === check.environment &&
    main === primary &&
    isDeepStrictEqual(others.sort(), rest.sort()) &&
    (!old.api || old.api === check.api) &&
    (!old.accessibility || old.accessibility === check.accessibility) &&
    (old.samples ?? 0) <= (check.samples ?? 0) &&
    ((old.expected === check.expected && old.source === check.source && old.ticket === check.ticket) ||
      request.equivalent?.(old, check) === true)
  );
}

function eligible(check: CaseEvidence, request: Request, latest: number) {
  return (
    check.verdict === "PASS" &&
    check.intent === "VERIFY FIX" &&
    check.started_ms > latest &&
    check.finished_ms >= check.started_ms &&
    check.environment === request.environment &&
    (check.trigger === undefined || check.trigger === request.trigger) &&
    !!check.screenshot &&
    /^[0-9a-f]{64}$/.test(check.digest) &&
    fresh(check, latest) &&
    belongsToPage(check, pageRoute(check.route))
  );
}

function considered(checks: readonly CaseEvidence[], key: string, failures: Groups, run: string) {
  return checks.filter((check) => {
    const group = failures.get(pageRoute(check.route));
    if (!check.finding)
      return (
        check.verdict === "FAIL" &&
        group?.some((old) => old.actual === check.actual && isDeepStrictEqual(identity(old), identity(check)))
      );
    if (!group || check.finding !== key || check.run !== run)
      throw new Error("Use confirmed affected Pages from this run.");
    return true;
  });
}

function coverage(failures: Groups, checks: readonly CaseEvidence[], request: Request, latest: number) {
  const covered: string[] = [],
    missing: string[] = [];
  let deployment: unknown[] | undefined;
  for (const [route, originals] of failures) {
    const group = checks.filter((c) => pageRoute(c.route) === route);
    const valid = group.every((check) => {
      if (!eligible(check, request, latest)) return false;
      const version = [
        check.deployment?.revisions ?? check.revision,
        check.deployment?.build ?? check.build,
        check.deployment?.correction,
      ];
      deployment ??= version;
      return isDeepStrictEqual(version, deployment);
    });
    const matched = valid && originals.every((old) => group.some((check) => verifies(old, check, request)));
    if (matched) covered.push(route);
    else missing.push(route);
  }
  return { covered, missing };
}

function saveCorrection(store: Store, row: SavedFinding, request: Request, checks: readonly CaseEvidence[]) {
  const last = checks.reduce((a, b) => (a.finished_ms > b.finished_ms ? a : b));
  transition(store.ledger, row, "VERIFIED FIXED", last);
  for (const proof of checks) {
    saveLink(
      store.ledger,
      row.finding_id,
      request,
      proof,
      proof.digest,
      proof === last ? "VERIFIED FIXED" : undefined,
    );
  }
}

export function verifyFinding(store: Store, key: string, request: Request, source: Source) {
  return write(store.ledger, () => {
    const { row, failures, latest } = original(store, key, request, source.read);
    const run = source.loadRun(request.run, key);
    const checks = considered(run, key, failures, request.run);
    const { covered, missing } = coverage(failures, checks, request, latest);
    const exercised = [...new Set(checks.map((item) => pageRoute(item.route)))];
    let status = row.status;
    if (!missing.length && status !== "VERIFIED FIXED") {
      saveCorrection(store, row, request, checks);
      if (!isDeepStrictEqual(run, source.loadRun(request.run, key)))
        throw new Error("Run Report changed during verification. Run finding verify again.");
      status = "VERIFIED FIXED";
    }
    return { status, exercised, covered, missing };
  });
}
