import { parse } from "graphql";
import type { Request } from "playwright-core";

export type Operation = { name: string; kind: string; text: string; variables: unknown };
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
function describe(entry: unknown): Operation {
  const { operationName, query, variables } = object(entry) ? entry : {};
  const name = typeof operationName === "string" ? operationName : "";
  const text = typeof query === "string" ? query : "";
  const node = find(text, name);
  return { name: node?.name?.value ?? name, kind: node?.operation ?? "unknown", text, variables };
}
function payload(req: Request): unknown {
  if (req.method() !== "GET") {
    const data = req.postDataBuffer();
    return data && data.length <= 262144 ? JSON.parse(data.toString()) : null;
  }
  const { variables, ...fields } = Object.fromEntries(new URL(req.url()).searchParams);
  return { ...fields, variables: variables && JSON.parse(variables) };
}
export function operations(req: Request): Operation[] {
  try {
    const body = payload(req);
    const entries = Array.isArray(body) ? body : [body];
    return entries.length <= 100 ? entries.map(describe) : [];
  } catch {
    return [];
  }
}
