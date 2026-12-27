import { isDeepStrictEqual } from "node:util";
import type { Database } from "better-sqlite3";
import { pageRoute } from "../core/endpoints.ts";
import { mask } from "../core/sanitize.ts";
import { complete, pageBounds, rowLimit } from "./_bounds.ts";
import {
  digest,
  getFinding,
  type Input,
  insertFinding,
  linkPage,
  prepare,
  type SavedFinding,
  type Store,
} from "./_records.ts";
import { write } from "./db.ts";

// The report reader supplies the assessed Attempt and digest over its original images (ADR-0016).
export type CaseEvidence = {
  batch: string;
  run: string;
  case: string;
  route: string;
  pages: readonly string[];
  ticket?: string;
  screenshot: string;
  digest: string;
  started_ms: number;
  finished_ms: number;
  verdict: "PASS" | "FAIL" | "BLOCKED";
  intent: string;
  expected: string;
  actual: string;
  source: string;
  conditions: string;
  checkpoint: string;
  trigger?: string;
  record: string;
  environment: string;
  revision: string;
  revision_source?: "config" | "history" | "observed" | "user" | "declared" | "unknown";
  run_started_ms?: number;
  configured_revision?: string;
  build?: string;
  unrecorded?: readonly string[];
  finding?: string;
  scope?: unknown;
  components?: readonly string[];
  fix_components?: readonly string[];
  api?: string;
  accessibility?: string;
  samples?: number;
  deployment?: {
    observed_ms: number;
    correction: string;
    build: string;
    revisions?: Readonly<Record<string, string>>;
    linked_components?: readonly string[];
  };
};
export type LoadBatch = (batch: string) => CaseEvidence | undefined;
export type Action = { trigger: string; dependency: string };
type Link = Action & { batch: string; route: string; digest: string; verified: number };
type Status = SavedFinding["status"];

export function identity(item: CaseEvidence) {
  return [item.expected, item.source, item.conditions, item.checkpoint, item.scope];
}

export function belongsToPage(item: CaseEvidence, route: string) {
  return pageRoute(item.route) === route && item.pages.some((name) => pageRoute(name) === route);
}

export function history(db: Database, key: string, limit: number, offset = 0) {
  const rows = db.prepare<
    [string, number, number],
    Link
  >(`SELECT batch,route,trigger,dependency,digest,verified
   FROM finding_batches WHERE finding_id=? ORDER BY sequence LIMIT ? OFFSET ?`);
  return rows.all(key, limit, offset);
}

export function evidence(link: Link, read: LoadBatch) {
  const proof = read(link.batch);
  if (
    !proof ||
    proof.batch !== link.batch ||
    proof.digest !== link.digest ||
    (proof.trigger !== undefined && proof.trigger !== link.trigger) ||
    !belongsToPage(proof, link.route)
  )
    throw new Error("Original Case Evidence changed. Keep this observation separate.");
  return proof;
}

function statuses(db: Database, key: string) {
  const rows = db
    .prepare<[string], { finished_ms: number; transition: Status }>(`SELECT finished_ms,transition
   FROM finding_batches WHERE finding_id=? AND transition IS NOT NULL ORDER BY sequence LIMIT ${rowLimit + 1}`)
    .all(key);
  return complete(rows);
}

export function saveLink(
  db: Database,
  key: string,
  link: Action,
  proof: CaseEvidence,
  delivery: string,
  transition?: Status,
) {
  db.prepare(`INSERT INTO finding_batches(batch,finding_id,route,trigger,dependency,digest,delivery,began_ms,
   finished_ms,verified,transition) VALUES(?,?,?,?,?,?,?,?,?,?,?)`).run(
    proof.batch,
    key,
    pageRoute(proof.route),
    link.trigger,
    link.dependency,
    proof.digest,
    delivery,
    proof.started_ms,
    proof.finished_ms,
    Number(proof.verdict === "PASS"),
    transition ?? null,
  );
}

export function transition(db: Database, row: SavedFinding, state: Status, item: CaseEvidence) {
  const last = statuses(db, row.finding_id).at(-1);
  if ((last?.transition ?? "OPEN") !== row.status || item.started_ms <= (last?.finished_ms ?? 0))
    throw new Error("Check the latest Finding Status. Use fresh Case Evidence.");
  const updated = db
    .prepare("UPDATE findings SET status=? WHERE finding_id=? AND status=?")
    .run(state, row.finding_id, row.status);
  if (!updated.changes) throw new Error("Finding Status changed. Check the recorded evidence.");
}

function confirmed(
  record: ReturnType<typeof prepare>,
  link: Action & { batch: string },
  proof: CaseEvidence | undefined,
) {
  const { route, data } = record;
  if (
    !proof ||
    !route ||
    proof.batch !== link.batch ||
    proof.verdict !== "FAIL" ||
    (proof.trigger !== undefined && proof.trigger !== link.trigger) ||
    !belongsToPage(proof, route)
  )
    throw new Error("Use the batch and Page of a confirmed failure.");
  const labels = [link.trigger, ...(link.dependency ? [link.dependency] : [])];
  const required = [...labels, proof.conditions, proof.checkpoint, proof.expected, proof.source];
  if (
    required.some((s) => /^(?:unknown|pending|unverified|ambiguous)?$/i.test(s.trim())) ||
    labels.some((s) => s.length > 180 || s !== mask(s).trim() || /\p{C}/u.test(s)) ||
    !/^[0-9a-f]{64}$/.test(proof.digest) ||
    !proof.screenshot ||
    proof.actual !== data.symptom ||
    (data.ticket_key !== null && data.ticket_key !== proof.ticket) ||
    (data.screenshot_path !== null && data.screenshot_path !== proof.screenshot)
  )
    throw new Error("Use the confirmed failure, trigger, conditions and original Case Evidence.");
  return proof;
}

function associate(store: Store, key: string, action: Action, current: CaseEvidence, read: LoadBatch) {
  const { ledger } = store;
  const row = getFinding(store, key);
  const [first] = history(ledger, key, 1);
  const prior = first && evidence(first, read);
  const route = pageRoute(current.route);
  if (
    !row ||
    !first ||
    !prior ||
    prior.verdict !== "FAIL" ||
    row.route !== first.route ||
    (route !== first.route && !action.dependency) ||
    first.dependency !== action.dependency ||
    first.trigger !== action.trigger ||
    current.actual !== prior.actual ||
    !isDeepStrictEqual(identity(current), identity(prior))
  )
    throw new Error("Finding match unconfirmed. Keep this observation separate.");
  linkPage(store, route, key);
  ledger
    .prepare("UPDATE findings SET last_seen_ms=max(last_seen_ms,?) WHERE finding_id=?")
    .run(current.finished_ms, key);
  if (row.status === "VERIFIED FIXED") {
    transition(ledger, row, "REOPENED", current);
    return "REOPENED";
  }
  return undefined;
}

function candidate(db: Database, hash: string) {
  return db
    .prepare<[string, string, string], string>(`SELECT finding_id FROM findings WHERE fingerprint=? OR
    substr(fingerprint,66)=? ORDER BY fingerprint=? DESC,id LIMIT 1`)
    .pluck()
    .get(hash, hash, hash);
}

export function recordFailure(
  store: Store,
  finding: Input,
  link: Action & { batch: string },
  read: LoadBatch,
) {
  const { ledger } = store;
  return write(ledger, () => {
    const record = prepare(store, finding);
    const proof = confirmed(record, link, read(link.batch));
    const delivery = digest(
      record.data,
      link.batch,
      link.trigger,
      link.dependency,
      proof.digest,
      proof.finding,
    );
    const saved = ledger
      .prepare<[string], { delivery: string; finding_id: string }>(
        "SELECT delivery,finding_id FROM finding_batches WHERE batch=?",
      )
      .get(link.batch);
    if (saved) {
      if (delivery !== saved.delivery)
        throw new Error("Recorded batch differs. Keep this observation separate.");
      return { finding_id: saved.finding_id, possible_match: "" };
    }
    const possible = candidate(ledger, record.hash);
    record.data.screenshot_path = mask(proof.screenshot).trim();
    const key = proof.finding || insertFinding(store, record, proof.finished_ms, proof.batch);
    const state = proof.finding ? associate(store, key, link, proof, read) : undefined;
    saveLink(ledger, key, link, proof, delivery, state);
    return { finding_id: key, possible_match: possible && possible !== key ? possible : "" };
  });
}

export function findingDetail(store: Store, key: string, read: LoadBatch, { limit = 5, offset = 0 } = {}) {
  pageBounds(limit, offset);
  const fields = getFinding(store, key);
  if (!fields) return undefined;
  const links = history(store.ledger, key, limit + 1, offset);
  const states = ["OPEN", ...statuses(store.ledger, key).map((row) => row.transition)];
  const sightings = links.slice(0, limit).map((link) => {
    try {
      return { ...link, proof: evidence(link, read) };
    } catch {
      return { ...link, proof: null };
    }
  });
  return { fields, states, sightings, more: links.length > limit };
}
