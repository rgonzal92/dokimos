import type * as v from "valibot";
import type { Command, Outcome } from "../browser/types.ts";
import type { mapQuery } from "../core/models.ts";

type MapLookupFn = (
  map: string,
  ledger: string,
  query: v.InferOutput<typeof mapQuery>,
) => string | { text: string; failed: boolean };
export type BrowserPort = {
  execute: (cmd: Command) => Promise<Outcome>;
  info: () => string | Promise<string>;
  close: () => Promise<void>;
};
export type Options = {
  browser?: BrowserPort;
  lookup?: MapLookupFn;
  clock?: () => Date;
  elapsed?: () => number;
  plugin?: string;
};

import { buildHash } from "../core/build.ts";
import { modes, operations } from "../core/operations.ts";
import { VERSION } from "../version.ts";

export function buildInfo(root?: string) {
  return `Dokimos ${VERSION} build=${buildHash(root)} act=plan,dialog,check,scroll,snapshot,snapshot_id,scope,find,hover,back,reload,burst map=query snapshot=scope,cursor,max_lines,find,info_only,snapshot_id`;
}
export function installedBuild(root?: string) {
  try {
    return buildInfo(root);
  } catch {
    return "";
  }
}
export const stale = () =>
  content("STALE_MCP_BUILD. Reconnect once and verify setup. Never replay actions.", true);
export function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
const repeat = (fields: string, type: string) =>
  Object.fromEntries(fields.split(" ").map((field) => [field, { type }]));
const step = {
  op: { enum: operations },
  ...repeat("target value scope save_as dialog", "string"),
};
const fields: Record<string, object> = {
  plan: {},
  steps: {
    type: "array",
    items: { type: "object", properties: step, required: ["op"] },
  },
  mode: { enum: modes },
  ...repeat("max_lines page top source max_nodes", "integer"),
  timeout: { type: "number" },
  ...repeat("burst screenshot snapshot info_only reload_auth files details", "boolean"),
};
const descriptions = {
  browser_act: "Authorized steps. Bind plan or run_id for receipts.",
  browser_snapshot: "Read controls. Scope by fresh snapshot_id.",
  browser_reset: "Reset browser. Never replay uncertain writes.",
  map_query: "Find source leads by mode and target. Page for more.",
};
function tool(name: keyof typeof descriptions, keys: string, required?: string) {
  const description = descriptions[name];
  const properties = Object.fromEntries(
    keys.split(" ").map((key) => [key, fields[key] ?? { type: "string" }]),
  );
  return {
    name,
    description,
    inputSchema: { type: "object", ...(required ? { required: [required] } : {}), properties },
  };
}
const tools = [
  tool("browser_act", "steps plan run_id burst screenshot snapshot snapshot_id scope find", "steps"),
  tool("browser_snapshot", "scope cursor max_lines find info_only snapshot_id"),
  tool("browser_reset", "reload_auth"),
  tool(
    "map_query",
    "mode target focus gaps setting cite page top source files details reason after timeout max_nodes plan_id",
    "mode",
  ),
];
export function hint(name: string, path: unknown[]) {
  const key = String(path[0]),
    item = String(path[2]);
  if (key === "steps" && path.length >= 2) {
    if (item !== "op" && Object.hasOwn(step, item)) return `Expected steps[i].${item} (string).`;
    return `Required steps[i].op must be one of ${operations.join(", ")}. Other fields: target, value, scope, save_as, dialog.`;
  }
  const properties = tools.find((t) => t.name === name)?.inputSchema.properties;
  if (properties && Object.hasOwn(properties, key) && key !== "steps") {
    if (key === "mode") return `Expected mode from ${modes.join(", ")}.`;
    return `Expected ${key} (${(properties[key] as { type?: string }).type ?? "batch or [decision, batch]"}).`;
  }
  return name === "browser_act"
    ? "Expected steps (1–20 objects with op). Use steps[i].scope."
    : "Expected only the listed tool fields in an object.";
}
export const error = (code: number, message: string) => ({ error: { code, message } });
export const content = (text: string, isError = false) => ({ content: [{ type: "text", text }], isError });
export type Payload = { result?: unknown; error?: { code: number; message: string } };
type Id = number | string | null;
type Response = Payload & { id: Id; jsonrpc: "2.0" };
const envelope = (id: Id, body: Payload): Response => ({ id, jsonrpc: "2.0", ...body });
type Dispatch = (params: Record<string, unknown>) => Promise<Payload>;
async function method(name: string, params: unknown, call: Dispatch): Promise<Payload> {
  if (!object(params)) return error(-32602, "Invalid params");
  switch (name) {
    case "initialize":
      return {
        result: {
          protocolVersion: "2024-11-05",
          serverInfo: { name: "dokimos", version: VERSION },
          capabilities: { tools: {} },
        },
      };
    case "ping":
      return { result: {} };
    case "tools/list":
      return { result: { tools } };
    case "tools/call":
      return call(params);
    default:
      return error(-32601, "Method not found");
  }
}
export async function reply(line: string | null, call: Dispatch | null): Promise<Response | undefined> {
  if (line === null || Buffer.byteLength(line) > 1048576)
    return envelope(null, error(-32600, "Request exceeds size limit"));
  let request: unknown;
  try {
    request = JSON.parse(line);
  } catch {
    return envelope(null, error(-32700, "Parse error"));
  }
  if (!object(request) || request.jsonrpc !== "2.0" || typeof request.method !== "string")
    return envelope(null, error(-32600, "Invalid request"));
  if (!("id" in request)) return;
  const { id, params = {}, method: name } = request;
  if (typeof id !== "string" && !(typeof id === "number" && Number.isSafeInteger(id)))
    return envelope(null, error(-32600, "Invalid id"));
  if (!call) return envelope(id, error(-32001, "Server busy"));
  try {
    return envelope(id, await method(name, params, call));
  } catch {
    return envelope(id, {
      result: content("Dokimos could not complete the call. Check setup and browser status.", true),
    });
  }
}
