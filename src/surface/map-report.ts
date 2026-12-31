import { hash } from "node:crypto";
import { readFileSync } from "node:fs";
import { extname } from "node:path";
import type * as v from "valibot";
import { trace } from "../codemap/trace/index.ts";
import type { mapQuery } from "../core/models.ts";
import { capLines, evidenceText, fence, fenceJson, isPrivate, shown } from "../core/sanitize.ts";
import { type Lookup, MapUnavailable, readMap } from "../store/codemap/lookup.ts";
import type { Warning } from "../store/codemap/types.ts";
import { impactData, impactJson, pageRow, sections } from "./impact-report.ts";

function fingerprint(...parts: unknown[]) {
  return hash("sha256", JSON.stringify(parts)).slice(0, 16);
}

function continuation(scope: string, generation: string, rows: unknown[], after: string | null) {
  const [gen, signature, position] = after?.split(".") ?? [];
  const current = fingerprint(generation);
  const restart = gen && gen !== current;
  const state = fingerprint(rows);
  const token = (i: number, g = current, s = state) => `${g}.${s}.${i}.${fingerprint(scope, g, s, i)}`;
  const start = Number(position);
  if (
    after !== null &&
    (!gen ||
      !signature ||
      !Number.isSafeInteger(start) ||
      start <= 0 ||
      after !== token(start, gen, signature) ||
      (!restart && (signature !== state || start >= rows.length)))
  )
    return;
  return { offset: after && !restart ? start : 0, restart, token };
}

function head(lines: string[], room: number, max: number) {
  const result: string[] = [];
  for (const line of lines) {
    room -= Buffer.byteLength(evidenceText(line)) + 1;
    if (room < 0 || result.length >= max) break;
    result.push(line);
  }
  return result;
}

const mismatch = {
  text: "This --after value does not match the lookup. Restart without --after.",
  outcome: "invalid" as const,
};

type ImpactQuery = { target: string | null; top: number; after: string | null; details: boolean };
function impactReport(map: Lookup, path: string, q: ImpactQuery): Answer {
  const target = q.target?.trim() ?? "";
  const data = impactData(map, target);
  const page = continuation(
    fingerprint(path, target, q.top),
    map.generation,
    data.hits.map(pageRow),
    q.after,
  );
  if (!page) return mismatch;
  const { offset, restart, token } = page;
  const lines = head(data.hits.slice(offset).map(pageRow), 14_000, q.top);
  const end = offset + lines.length;
  const more = end < data.hits.length;
  if (q.details) {
    const next = (n: number) => (n && offset + n < data.hits.length ? token(offset + n) : null);
    if (more && end === offset) map.gaps.add("Impact path too long. Paths remaining unknown. Use Trace.");
    const json = impactJson(map, data, data.hits.slice(offset, end), next);
    return { outcome: "ok", text: fenceJson(json), data: json };
  }
  if (more)
    lines.push(
      end > offset
        ? `Gaps: affected Pages not shown (${data.hits.length - end}). Repeat with --after ${token(end)}`
        : "Gap: Impact path too long. Paths remaining unknown. Use Trace.",
    );
  if (restart) lines.unshift("Generation changed. Restarted this Impact lookup from the first Page.");
  return impactText(map, lines, sections(map, data, data.hits.slice(offset, end)));
}
const textBytes = 30_000 - Buffer.byteLength(`${fence("")}\ngeneration=`) - 64;
function appendReport(
  lines: string[],
  rows: string[],
  maxRows: number,
  maxBytes: number,
  omitted: (remaining: number) => string,
): Answer {
  const reserved = Buffer.byteLength(evidenceText([...lines, omitted(rows.length)].join("\n")));
  const kept = head(rows, Math.min(maxBytes, textBytes - reserved), maxRows);
  lines.push(...kept);
  if (kept.length < rows.length) lines.push(omitted(rows.length - kept.length));
  return {
    outcome: "ok",
    text: fence(lines.join("\n"), { maxBytes: textBytes, maxChars: 30_000, maxLines: lines.length }),
  };
}

function impactText(map: Lookup, lines: string[], details: string[]): Answer {
  const extra = [...[...map.gaps].map((g) => `Gap: ${g}`), ...details];
  if (!lines.length && !extra.length)
    lines.push("No matches in saved evidence. Paths remaining unknown. Try Find or Trace.");
  return appendReport(
    lines,
    extra,
    1000,
    29_800 - Buffer.byteLength(evidenceText(lines.join("\n"))),
    (n) => `Gap: Additional lines omitted. ${n} lines clipped. Try Trace.`,
  );
}

type Warnings = {
  source: number | null;
  files: boolean;
  details: boolean;
  reason: string | null;
  after: string | null;
};

function warningRows(entries: Warning[], q: Warnings) {
  const counts = new Map<string, number>();
  let assets = 0;
  for (const w of entries) {
    if (q.reason !== null && q.reason !== w.reason) continue;
    if (q.files && !q.reason && w.reason === "asset import") {
      assets++;
      continue;
    }
    const ext = shown(extname(w.path) || "other");
    const kind = w.reason.includes("alias") ? "alias" : "unresolved";
    const path = shown(w.path);
    const detail = q.details && w.target && path !== "[withheld]" ? ` -> ${shown(w.target)}` : "";
    const reason = isPrivate(w.reason) ? "[withheld]" : w.reason.slice(0, 128).replace(/\s+/g, " ");
    const key = `${q.files ? "" : `Source ${q.source} `}${ext} ${kind}= (${reason})${q.files ? ` ${path}${detail}` : ""}`;
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  const rows = [...counts].sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => k.replace("=", `=${v}`));
  return { rows, assets };
}

function unresolvedReport(map: Lookup, path: string, q: Warnings) {
  const ids = map.sources(),
    repo = ids[(q.source ?? 0) - 1];
  if (!repo) return { text: `Use a source from 1 to ${ids.length}.`, outcome: "invalid" as const };
  const entries = map.warnings(repo);
  if (q.reason !== null && !entries.some((w) => w.reason === q.reason))
    return { text: "Use an exact reason label from the saved warning counts.", outcome: "invalid" as const };
  return renderWarnings(map, q, entries, fingerprint(path, repo, q.source, q.details, q.reason));
}
function renderWarnings(map: Lookup, q: Warnings, entries: Warning[], scope: string) {
  const { rows, assets } = warningRows(entries, q);
  const page = continuation(scope, map.generation, rows, q.after);
  if (!page || page.restart) return mismatch;
  const lines = [...map.gaps].map((g) => `Gap: ${g}`);
  if (q.files) lines.push(`Source ${q.source} · warnings by file${q.details ? " and target" : ""}`);
  if (!rows.length)
    lines.push(q.files ? "No matching warnings." : `Source ${q.source} has no unresolved references.`);
  if (assets) lines.push(`Left out ${assets} asset imports. Add --reason "asset import".`);
  return appendReport(lines, rows.slice(page.offset), q.files ? 50 : 10000, q.files ? 5400 : 29600, (n) =>
    q.files
      ? `${n} rows remaining. Repeat with --after ${page.token(rows.length - n)}`
      : "Gap: Additional warning groups omitted. Use --files.",
  );
}

type GapPage = { gaps: string | null; timeout: number | null; max_nodes: number | null; cite: string | null };
function notices(map: Lookup) {
  const groups = new Map<string, string[]>();
  for (const text of map.gaps) {
    const key = text.split(" at ")[0] ?? text;
    const lines = groups.get(key) ?? [];
    lines.push(text);
    groups.set(key, lines);
  }
  return [...groups.values()].map((lines) => {
    const suffix = lines.length > 1 ? ` (+${lines.length - 1} more)` : "";
    return capLines(`Gap: ${lines[0]}${suffix}`, { maxBytes: 350 });
  });
}

function traceReport(map: Lookup, path: string, { gaps, ...options }: GapPage, lines: string[]) {
  const warnings = notices(map);
  const page = continuation(fingerprint(path, options), map.generation, warnings, gaps);
  if (!page || page.restart)
    return fence("Saved gaps changed or continuation invalid. Restart the original query.");
  const selected = head(warnings.slice(page.offset), options.cite ? 450 : 1400, 6);
  const end = page.offset + selected.length;
  if (end < warnings.length)
    selected.push(
      `partial: ${warnings.length - end} gap groups omitted. Repeat with --gaps ${page.token(end)}`,
    );
  const header = gaps === null ? lines.slice(0, 1) : [];
  const intro = [...header, ...selected];
  const room = 2620 - Buffer.byteLength(evidenceText(intro.join("\n")));
  const details = gaps === null ? lines.slice(1) : [];
  const kept = head(details, room, 53 - intro.length);
  const result = [...intro, ...kept];
  if (kept.length < details.length)
    result.push(`Gap: partial: ${details.length - kept.length} lines omitted. Narrow or expand a citation.`);
  return fence(result.join("\n"), { maxBytes: 2700, wholeLines: true });
}

export type Answer = {
  data?: unknown;
  saved?: number;
  generation?: string;
  text: string;
  outcome: "ok" | "invalid" | "failed" | "timeout" | "unavailable";
};

type LookupRequest = {
  scope?: ReturnType<typeof import("../store/facts.ts").factScope>;
  forTicket?: boolean;
  map: string;
  ledger: string;
  q: v.InferOutput<typeof mapQuery> & { inventory: boolean };
};
export type Request = LookupRequest | { map: string; q?: never };
function render(
  map: Lookup,
  { q, map: path, forTicket }: LookupRequest,
  context?: typeof import("./context-packet.ts"),
): Answer {
  for (const id of map.offline())
    map.gaps.add(`Source ${map.sources().indexOf(id) + 1} offline. Run map sync when available.`);
  if (q.mode === "unresolved") return unresolvedReport(map, path, q);
  if (q.mode === "impact") return impactReport(map, path, q);
  if (context) return context.report(map, q, forTicket);
  return { outcome: "ok", text: traceReport(map, path, q, trace(map, q)), saved: map.saved };
}

if (import.meta.main) {
  try {
    const request: Request = JSON.parse(readFileSync(0, "utf8"));
    const context = request.q?.mode === "context" ? await import("./context-packet.ts") : undefined;
    const result = readMap(
      request.map,
      request.q?.max_nodes ?? (["impact", "context"].includes(request.q?.mode ?? "") ? 50_000 : 8000),
      request.q && ["find", "trace", "context"].includes(request.q.mode) ? request.ledger : undefined,
      (map) => ({
        ...(request.q ? render(map, request, context) : { outcome: "ok", text: "" }),
        generation: map.generation,
      }),
      request.q ? request.scope : undefined,
    );
    process.stdout.write(JSON.stringify(result));
  } catch (error) {
    if (error instanceof MapUnavailable) process.stdout.write(JSON.stringify({ unavailable: error.reason }));
    else process.exitCode = 1;
  }
}
