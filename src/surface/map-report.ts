import { hash } from "node:crypto";
import { readFileSync } from "node:fs";
import { extname } from "node:path";
import type * as v from "valibot";
import { chain, concerns, lines as facts } from "../codemap/trace/facts.ts";
import { trace } from "../codemap/trace/index.ts";
import { impact } from "../codemap/trace/paths.ts";
import type { mapQuery } from "../core/models.ts";
import { capLines, evidenceText, fence, isPrivate, shown, shownPattern } from "../core/sanitize.ts";
import { type Lookup, readMap } from "../store/codemap/lookup.ts";
import type { Warning } from "../store/codemap/types.ts";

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

function impactReport(map: Lookup, path: string, target: string, top: number, after: string | null) {
  const { hits, forward } = impact(map, target);
  const rows = hits.map((h) => `${shownPattern(h.route)} (30-day File Changes ${h.churn}) ${h.reason}`);
  const page = continuation(fingerprint(path, target, top), map.generation, rows, after);
  if (!page) return mismatch;
  const { offset, restart, token } = page;
  const lines = head(rows.slice(offset), 29100, top);
  const end = offset + lines.length;
  if (end < hits.length)
    lines.push(
      end > offset
        ? `Gaps: affected Pages not shown (${hits.length - end}). Repeat with --after ${token(end)}`
        : "Gap: Impact path too long. Paths remaining unknown. Use Trace.",
    );
  if (restart) lines.unshift("Generation changed. Restarted this Impact lookup from the first Page.");
  const selected = hits.slice(offset, end).flatMap((h) => h.path);
  const nodes = [...new Set([...selected, ...forward.nodes])];
  concerns(map, nodes);
  const extra = [...[...map.gaps].map((g) => `Gap: ${g}`), ...nodes.map(chain), ...facts(nodes)];
  const kept = head(extra, 29800 - Buffer.byteLength(evidenceText(lines.join("\n"))), 1000);
  lines.push(...kept);
  if (kept.length < extra.length)
    lines.push(`Gap: Additional lines omitted. ${extra.length - kept.length} lines clipped. Try Trace.`);
  if (!lines.length) lines.push("No matches in saved evidence. Paths remaining unknown. Try Find or Trace.");
  return {
    outcome: "ok" as const,
    text: fence(lines.join("\n"), { maxBytes: 29940, maxChars: 30000, maxLines: lines.length }),
  };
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
  const entries = map.warnings().filter((w) => w.repo === repo);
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
  const kept = q.files ? head(rows.slice(page.offset), 5400, 50) : head(rows, 29600, 10000);
  lines.push(...kept);
  const end = page.offset + kept.length;
  if (end < rows.length)
    lines.push(
      q.files
        ? `${rows.length - end} rows remaining. Repeat with --after ${page.token(end)}`
        : "Gap: Additional warning groups omitted. Use --files.",
    );
  return {
    text: fence(lines.join("\n"), { maxBytes: 29940, maxLines: lines.length, maxChars: 30000 }),
    outcome: "ok" as const,
  };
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
  text: string;
  outcome: "ok" | "invalid" | "failed" | "timeout";
};

export type Request = {
  map: string;
  ledger: string;
  q: v.InferOutput<typeof mapQuery> & { inventory: boolean };
};
function render(
  map: Lookup,
  { q, map: path }: Request,
  context?: typeof import("./context-packet.ts"),
): Answer {
  for (const id of map.offline())
    map.gaps.add(`Source ${map.sources().indexOf(id) + 1} offline. Run map sync when available.`);
  if (q.mode === "unresolved") return unresolvedReport(map, path, q);
  if (q.mode === "impact") return impactReport(map, path, q.target?.trim() ?? "", q.top, q.after);
  if (context) return context.report(map, q);
  return { outcome: "ok", text: traceReport(map, path, q, trace(map, q)), saved: map.saved };
}

if (import.meta.main) {
  try {
    const request: Request = JSON.parse(readFileSync(0, "utf8"));
    const context = request.q.mode === "context" ? await import("./context-packet.ts") : undefined;
    const result = readMap(
      request.map,
      request.q.max_nodes ?? 8000,
      ["find", "trace", "context"].includes(request.q.mode) ? request.ledger : undefined,
      (map) => render(map, request, context),
    );
    process.stdout.write(JSON.stringify(result));
  } catch {
    process.exitCode = 1;
  }
}
