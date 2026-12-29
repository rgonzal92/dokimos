import { parse } from "graphql";
import type { Request } from "playwright-core";

type Operation = { name: string; kind: string; text: string; variables: unknown };
export type Operations = { batch: boolean; entries: Operation[] };
export const graphName = /^[_A-Za-z]\w*$/;
export function object(item: unknown): item is Record<string, unknown> {
  return typeof item === "object" && !!item && !Array.isArray(item);
}
function find(text: string, name: string) {
  if (!text || text.length > 65536) return;
  try {
    const found = parse(text, { maxTokens: 10000 }).definitions.filter(
      (node) => node.kind === "OperationDefinition" && (!name || node.name?.value === name),
    );
    const node = found[0];
    if (node?.kind === "OperationDefinition" && found.length === 1) return node;
  } catch {}
}
function persisted(id: unknown) {
  return (
    object(id) &&
    id.version === 1 &&
    typeof id.sha256Hash === "string" &&
    /^[\da-f]{64}$/i.test(id.sha256Hash)
  );
}
function describe(entry: unknown, get: boolean): Operation | undefined {
  if (!object(entry)) return;
  const { operationName, query, variables, extensions } = entry;
  if (variables != null && !object(variables)) return;
  if (extensions != null && !object(extensions)) return;
  const id = extensions?.persistedQuery;
  if (id !== undefined && !persisted(id)) return;
  const name = operationName ?? "";
  if (typeof name !== "string" || (name && !graphName.test(name))) return;
  if (query == null) {
    if (get || name || id) return { name, kind: "unknown", text: "", variables };
    return;
  }
  if (typeof query !== "string") return;
  const node = find(query, name);
  if (node) return { name: node.name?.value ?? name, kind: node.operation, text: query, variables };
}
function payload(req: Request): unknown {
  if (req.method() === "POST") {
    const data = req.postDataBuffer();
    return data && data.length <= 262144 ? JSON.parse(data.toString()) : null;
  }
  if (req.method() !== "GET" || req.url().length > 262144) return;
  const params = new URL(req.url()).searchParams;
  if (["query", "operationName", "variables", "extensions"].some((key) => params.getAll(key).length > 1))
    return;
  const { variables, extensions, ...fields } = Object.fromEntries(params);
  return {
    ...fields,
    variables: variables && JSON.parse(variables),
    extensions: extensions && JSON.parse(extensions),
  };
}
export function operations(req: Request): Operations {
  const unsupported = { batch: false, entries: [] };
  try {
    const body = payload(req);
    const rows = Array.isArray(body) ? body : [body];
    if (rows.length > 100) return unsupported;
    const entries = [];
    for (const row of rows) {
      const entry = describe(row, req.method() === "GET");
      if (!entry) return unsupported;
      entries.push(entry);
    }
    return { batch: Array.isArray(body), entries };
  } catch {
    return unsupported;
  }
}
