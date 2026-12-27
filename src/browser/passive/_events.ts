import { hash } from "node:crypto";
import { parse } from "graphql";
import type { ConsoleMessage, Request } from "playwright-core";
import { fence, isPrivate, mask } from "../../core/sanitize.ts";

export type Detail = Record<string, string | number>;
export type State = {
  graph: boolean;
  fetch: boolean;
  assigned: boolean;
  status: number;
  started: number;
  phase: string;
};
const withheld = "[withheld]";
const words = new Set(
  (
    "at blocked connection denied deprecated error expected failed for found from invalid load memory " +
    "missing network not null of origin refused request resource response retry script startup timeout " +
    "to unavailable unsupported warning"
  ).split(" "),
);

function message(text: string) {
  if (text.length > 2048 || /\b[A-Z0-9_]{6,}\b|[{}<>]/.test(text) || isPrivate(text) || mask(text) !== text)
    return withheld;
  return text
    .replace(/\s+/g, " ")
    .replace(/"[^"]*"|'[^']*'|`[^`]*`|\S*[=?:%/\\@.]\S*|[\w-]{24,}|\b\w*\d\w*\b/g, withheld)
    .slice(0, 200);
}
function preview(text: string) {
  const fields = message(text)
    .toLowerCase()
    .split(" ")
    .map((word) => (words.has(word) ? word : withheld));
  return fields
    .filter((v, i) => v !== fields[i - 1])
    .join(" ")
    .slice(0, 200);
}
function label(value: string) {
  return /^[A-Za-z-]{1,32}$/.test(value) && !isPrivate(value) && !/^[A-Z]{7,}$/.test(value)
    ? value
    : withheld;
}
function filename(url: string) {
  const match = /([^/]+)\.(tsx?|jsx?|mjs)$/.exec(url.split(/[?#]/)[0] ?? "");
  return match ? `${label(match[1] ?? "")}.${match[2]}` : "";
}
function operation(req: Request) {
  try {
    const data = req.postDataBuffer();
    const post: unknown = data && data.length <= 262144 ? JSON.parse(data.toString()) : null;
    if (object(post)) {
      const { operationName: name, query } = post;
      if (typeof query === "string" && query.length <= 16384) {
        const definitions = parse(query, { maxTokens: 2000 }).definitions.filter(
          (node) => node.kind === "OperationDefinition" && (!name || node.name?.value === name),
        );
        const node = definitions[0];
        if (node?.kind === "OperationDefinition" && definitions.length === 1)
          return {
            operation: node.name ? label(node.name.value) : "anonymous",
            operation_kind: node.operation,
          };
      }
      if (typeof name === "string") return { operation: label(name), operation_kind: "unknown" };
    }
  } catch {}
  return { operation: "", operation_kind: "unknown" };
}
export class Events {
  readonly counts: Record<string, number> = {
    console: 0,
    page: 0,
    http: 0,
    graphql_checked: 0,
    graphql_errors: 0,
    graphql_incomplete: 0,
  };
  readonly errors: string[] = [];
  readonly details: Detail[] = [];
  readonly #raw: [Detail, Detail][] = [];
  #bytes = 0;
  dropped = 0;
  readonly #since: number;
  constructor(since: number) {
    this.#since = since;
  }
  add(kind: string, text = "", n = 1) {
    this.counts[kind] = (this.counts[kind] ?? 0) + n;
    if (!text) return;
    if (this.errors.length === 30) this.errors.shift();
    this.errors.push(fence(text, { maxLines: 3, maxChars: 300 }));
  }
  approve(row: Detail) {
    row.kind = "notice";
    this.add("console", "", -1);
    this.add("approved_notice");
    const signal = fence("console.error"),
      index = this.errors.indexOf(signal);
    if (index !== -1) this.errors.splice(index, 1);
    if (this.counts.console && !this.errors.includes(signal)) this.errors.push(signal);
  }
  #keep(kind: string, at_ms: number, phase: string, other: Detail) {
    const row: Detail = { kind, at_ms, phase, ...other };
    if (kind.startsWith("unassigned_")) row.window_start_ms = this.#since;
    const size = Buffer.byteLength(JSON.stringify(row)) + 1 + (kind === "console" ? 80 : 0);
    if (this.details.length < 24 && this.#bytes + size <= 16382) {
      this.#bytes += size;
      this.details.push(row);
    } else {
      this.dropped++;
      if (/(?:graphql|http)$/.test(kind)) this.#replace(row, size);
    }
    return row;
  }
  #replace(row: Detail, bytes: number) {
    for (const [i, old] of this.details.entries()) {
      if (old.kind !== "console" && old.kind !== "notice") continue;
      const size = this.#bytes + bytes - Buffer.byteLength(JSON.stringify(old)) - 1;
      if (size <= 16382) {
        this.details[i] = row;
        this.#bytes = size;
        return;
      }
    }
  }
  page(kind: string, at: number, phase: string, error: Error) {
    this.#keep(kind, at, phase, { name: label(error.name), message: message(error.message) });
  }
  console(kind: string, at: number, phase: string, msg: ConsoleMessage) {
    const loc = msg.location(),
      type = msg.type(),
      text = msg.text();
    return this.#keep(kind, at, phase, { type, message: preview(text), file: filename(loc.url) });
  }
  retain(row: Detail, msg: ConsoleMessage) {
    const loc = msg.location(),
      text = msg.text();
    if (this.#raw.length < 24)
      this.#raw.push([
        row,
        {
          text: text.slice(0, 8192),
          url: loc.url.slice(0, 2048),
          line: loc.lineNumber,
          column: loc.columnNumber,
        },
      ]);
  }
  raw() {
    return this.#raw.map(([row, fields]) => ({ ...row, ...fields }));
  }
  network(req: Request, state: State, at: number, reason: string, detail = "") {
    const type = state.graph ? "graphql" : "http",
      kind = state.assigned ? type : `unassigned_${type}`;
    const path = new URL(req.url()).pathname
      .split("/")
      .slice(0, 10)
      .map((v) => (v ? label(v) : ""))
      .join("/");
    const failure = req.failure()?.errorText ?? "";
    const row: Detail = {
      path,
      method: label(req.method()),
      resource: label(req.resourceType()),
      status: state.status,
      started_ms: state.started,
      duration_ms: Math.max(0, at - state.started),
      reason,
      failure: !failure || /^net::ERR_[A-Z_]{1,60}$/.test(failure) ? failure : "transport failure",
    };
    if (state.graph) Object.assign(row, operation(req), { message: detail.slice(0, 200) });
    this.#keep(kind, at, state.phase, row);
  }
}

export function endpoint(req: Request) {
  const url = new URL(req.url());
  const key = JSON.stringify([req.method(), url.protocol, url.hostname, url.port, url.pathname]);
  return `endpoint ${hash("sha256", key).slice(0, 12)}`;
}
function object(item: unknown): item is Record<string, unknown> {
  return typeof item === "object" && !!item && !Array.isArray(item);
}
export function graph(body: unknown) {
  const rows = Array.isArray(body) ? body : [body];
  if (!rows.length || rows.length > 10000) return;
  let errors = 0;
  const messages: string[] = [];
  for (const row of rows) {
    if (!object(row)) return;
    const list = "errors" in row ? row.errors : [];
    if (!Array.isArray(list) || (row.data == null ? !list.length : !object(row.data))) return;
    errors += list.length;
    for (const error of list.slice(0, 4 - messages.length)) {
      if (object(error) && typeof error.message === "string") messages.push(message(error.message));
    }
  }
  return { errors, detail: messages.join(" | ") };
}
