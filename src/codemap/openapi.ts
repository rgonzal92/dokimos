import * as v from "valibot";
import { parse } from "yaml";
import { restContract } from "../core/endpoints.ts";
import { codeSymbol } from "../core/models.ts";
import { choice, describeRule } from "../core/rules.ts";
import { mask, shown, shownPattern } from "../core/sanitize.ts";
import type { CodeSymbol } from "../store/codemap/types.ts";

type ObjectMap = Record<string, unknown>;
type Contract = { rules: CodeSymbol["rules"]; issues: Set<string> };
const withheld = "OpenAPI unsafe or unsupported constraint withheld";
function object(value: unknown): ObjectMap {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as ObjectMap) : {};
}
function name(value: unknown): value is string {
  return (
    typeof value === "string" &&
    /^[\w.-]{1,64}$/.test(value) &&
    shown(value) === value &&
    mask(value) === value
  );
}
function route(path: string) {
  if (
    path.length > 180 ||
    !path.startsWith("/") ||
    path.includes("//") ||
    mask(path) !== path ||
    path.split("/").some((part) => part && !/^(?:[\w.-]+|\{\w+\})$/.test(part)) ||
    shownPattern(path) !== path ||
    path.split("/").includes(".")
  )
    return;
  const names: string[] = [];
  const pathname = path.replace(/\{\w+\}/g, (key) => `:p${names.push(key)}`);
  const pattern = new URLPattern({ pathname });
  return pattern.pathname.replace(/:p(\d+)/g, (_, i) => names[Number(i) - 1] ?? "");
}
type Walk = { doc: ObjectMap; issues: Set<string>; remaining: number; chars: number; active: Set<object> };
function pointer(doc: ObjectMap, reference: string) {
  let part: unknown = doc;
  if (reference.length > 2048) return;
  let parts: string[];
  try {
    parts = decodeURIComponent(reference.slice(2)).split("/");
  } catch {
    return;
  }
  for (const token of parts) {
    if (/~(?![01])/.test(token)) return;
    const key = token.replaceAll("~1", "/").replaceAll("~0", "~");
    if (!part || typeof part !== "object" || !Object.hasOwn(part, key)) return;
    part = (part as ObjectMap)[key];
  }
  return part;
}
function referenced(w: Walk, ref: unknown, hops: number) {
  if (typeof ref !== "string" || !ref.startsWith("#/")) w.issues.add("OpenAPI external reference refused");
  else if (hops >= 32) w.issues.add("OpenAPI reference depth exceeds 32");
  else {
    const target = pointer(w.doc, ref);
    if (target && typeof target === "object") {
      if (!w.active.has(target)) return target;
      w.issues.add("OpenAPI reference cycle");
    } else w.issues.add("OpenAPI reference unavailable");
  }
}
function reference(w: Walk, item: ObjectMap, hops: number, depth: number, inSchema: boolean): unknown {
  const target = referenced(w, item.$ref, hops);
  if (!target) return {};
  const resolved = expand(w, target, hops + 1, depth + 1, inSchema);
  if (!inSchema || typeof w.doc.openapi !== "string" || !w.doc.openapi.startsWith("3.1")) return resolved;
  const { $ref: _, ...siblings } = item;
  return Object.keys(siblings).length
    ? { allOf: [resolved, expand(w, siblings, hops, depth + 1, inSchema)] }
    : resolved;
}
function expand(w: Walk, input: unknown, hops = 0, depth = 0, inSchema = false): unknown {
  if (typeof input === "string") w.chars -= input.length;
  if (--w.remaining < 0 || w.chars < 0 || depth > 96) throw RangeError();
  if (!input || typeof input !== "object") return input;
  if (w.active.has(input)) {
    w.issues.add("OpenAPI reference cycle");
    return {};
  }
  w.active.add(input);
  try {
    const child = (value: unknown) => expand(w, value, hops, depth + 1, inSchema);
    if (Array.isArray(input)) return input.map(child);
    const item = object(input);
    if ("$ref" in item) return reference(w, item, hops, depth, inSchema);
    const entries = Object.entries(item);
    for (const [key] of entries) w.chars -= key.length;
    return Object.fromEntries(
      entries.map(([key, value]) => [key, expand(w, value, hops, depth + 1, inSchema || key === "schema")]),
    );
  } finally {
    w.active.delete(input);
  }
}
function choices(field: string, values: unknown, c: Contract) {
  if (!Array.isArray(values) || !values.length) return;
  const options: string[] = [];
  for (const value of values) {
    const option = choice(value);
    if (!option || option.includes("|") || option === "?") {
      c.issues.add(withheld);
      return;
    }
    options.push(option);
  }
  const text = options.sort().join("|");
  if (text.length <= 520 && describeRule(field, "enum", text) === `${field} enum ${text}`)
    c.rules.push([field, "enum", text]);
  else c.issues.add(withheld);
}
function constraints(s: ObjectMap, field: string, c: Contract) {
  const length = s.type === "string" || "minLength" in s || "maxLength" in s;
  if (length) c.rules.push([field, "type", "text"]);
  if (s.type === "number" || s.type === "integer" || "minimum" in s || "maximum" in s)
    c.rules.push([field, "type", "number"]);
  if (s.type === "integer") c.rules.push([field, "int", ""]);
  for (const [value, rule] of [
    [s.minimum ?? s.minLength, s.exclusiveMinimum === true ? "GreaterThan" : "min"],
    [s.maximum ?? s.maxLength, s.exclusiveMaximum === true ? "LessThan" : "max"],
    [s.exclusiveMinimum, "GreaterThan"],
    [s.exclusiveMaximum, "LessThan"],
  ] as const) {
    if (typeof value === "number" && Number.isFinite(value)) c.rules.push([field, rule, String(value)]);
  }
  if (s.pattern !== undefined) {
    if (
      typeof s.pattern === "string" &&
      s.pattern.length <= 120 &&
      describeRule(field, "pattern", s.pattern) === `${field} pattern ${s.pattern}`
    )
      c.rules.push([field, "pattern", s.pattern]);
    else c.issues.add(withheld);
  }
  choices(field, s.enum, c);
}
function schema(input: unknown, field: string, c: Contract) {
  const value = object(input);
  constraints(value, field || "body", c);
  const required = new Set(Array.isArray(value.required) ? value.required : []);
  if (Array.isArray(value.allOf)) for (const child of value.allOf) schema(child, field, c);
  if (value.oneOf || value.anyOf) c.issues.add(withheld);
  const fields = object(value.properties),
    prefix = field ? `${field}.` : "";
  for (const key of new Set([...Object.keys(fields), ...required])) {
    if (!name(key) || prefix.length + key.length > 80) {
      c.issues.add(withheld);
      continue;
    }
    const full = prefix + key;
    if (required.has(key)) c.rules.push([full, "required", ""]);
    if (Object.hasOwn(fields, key)) schema(fields[key], full, c);
  }
}
function body(input: unknown, c: Contract) {
  const request = object(input);
  if (request.required === true) c.rules.push(["body", "required", ""]);
  const formats = object(request.content);
  const alternatives = Object.keys(formats);
  if (alternatives.length > 1) c.issues.add(withheld);
  const key = Object.hasOwn(formats, "application/json") ? "application/json" : alternatives[0];
  if (key) schema(object(formats[key]).schema, "", c);
}
function parameters(shared: unknown, local: unknown, c: Contract) {
  const params = new Map<string, ObjectMap>();
  for (const input of [shared, local]) {
    if (!Array.isArray(input)) continue;
    for (const value of input) {
      const p = object(value);
      if (
        !name(p.name) ||
        !name(p.in) ||
        !["query", "path", "header", "cookie", "body", "formData"].includes(p.in)
      ) {
        c.issues.add(withheld);
        continue;
      }
      params.set(`${p.in}.${p.name}`, p);
    }
  }
  for (const [field, p] of params) {
    if (p.in === "body") {
      if (p.required === true) c.rules.push(["body", "required", ""]);
      schema(p.schema, "", c);
      continue;
    }
    if (p.required === true) c.rules.push([field, "required", ""]);
    schema(p.schema ?? p, field, c);
  }
}
function endpoint(path: string, verb: string, item: ObjectMap, op: ObjectMap, issues = new Set<string>()) {
  const c: Contract = { rules: [], issues };
  parameters(item.parameters, op.parameters, c);
  body(op.requestBody, c);
  const statuses = Object.keys(object(op.responses))
    .filter((k) => /^[1-5](?:\d\d|XX)$/.test(k))
    .sort();
  if (statuses.length) c.rules.push(["response", "status", statuses.join("|")]);
  const aliases = [path];
  if (name(op.operationId)) aliases.push(op.operationId);
  return v.parse(codeSymbol, {
    kind: "contract",
    name: restContract(verb, path)[0] ?? path,
    category: verb,
    owner: "openapi",
    line: 1,
    aliases,
    rules: c.rules,
  });
}
const limited = "OpenAPI expansion limit reached";
function extract(w: Walk, path: string, verb: string, item: ObjectMap, value: unknown, hops: number) {
  try {
    const op = object(expand(w, value, hops));
    const shared = { parameters: expand(w, item.parameters, hops) };
    const symbol = endpoint(path, verb, shared, op, w.issues);
    if (symbol.rules.length > 512) {
      w.issues.add(`OpenAPI: ${symbol.rules.length - 512} additional rules omitted`);
      symbol.rules.length = 512;
    }
    return symbol;
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
  }
  w.issues.add(limited);
  return endpoint(path, verb, {}, {});
}
function serverUrl(input: unknown) {
  if (typeof input !== "string" || input.length > 512 || /[{}%?#\\@\s]/.test(input) || input.includes(".."))
    return;
  try {
    const path = /^https?:\/\//i.test(input) ? new URL(input).pathname : input;
    if (!route(path)) return;
    return path.replace(/\/$/, "");
  } catch {
    return;
  }
}
function prefix(doc: ObjectMap, item: ObjectMap, operation: unknown) {
  if (doc.swagger !== undefined) return doc.basePath === undefined ? "" : serverUrl(doc.basePath);
  const servers = object(operation).servers ?? item.servers ?? doc.servers;
  if (servers === undefined) return "";
  if (!Array.isArray(servers) || servers.length > 32) return;
  if (!servers.length) return "";
  const paths = new Set(servers.map((server) => serverUrl(object(server).url)));
  if (paths.size === 1) return paths.values().next().value;
}
function pathItem(target: unknown, w: Walk) {
  let item = object(target),
    hops = 0;
  w.issues.clear();
  while ("$ref" in item) {
    w.active.add(item);
    const next = referenced(w, item.$ref, hops++);
    if (!next) break;
    item = object(next);
  }
  w.active.clear();
  return { item, hops, pathIssues: [...w.issues] };
}
function endpoints(
  path: string,
  target: unknown,
  w: Walk,
  symbols: CodeSymbol[],
  notes: Set<string>,
  line: number,
) {
  const { item, hops, pathIssues } = pathItem(target, w);
  for (const issue of pathIssues) notes.add(issue);
  const parts = Object.entries(item);
  w.remaining -= parts.length;
  for (const [method, value] of parts) {
    if (!/^(get|put|post|patch|delete|head|options|trace)$/.test(method)) continue;
    w.issues = new Set(pathIssues);
    const base = prefix(w.doc, item, value);
    if (base === undefined || base.length + path.length > 180) {
      notes.add("OpenAPI server path unavailable or ambiguous");
      continue;
    }
    if (symbols.length >= 1024) {
      notes.add(limited);
      return;
    }
    const symbol = extract(w, base + path, method.toUpperCase(), item, value, hops);
    symbol.line = line;
    symbol.issues.push(...w.issues);
    for (const issue of w.issues) notes.add(issue);
    symbols.push(symbol);
  }
}
function decode(source: string) {
  const text = source.replace(/^\uFEFF/, "");
  try {
    return JSON.parse(text);
  } catch {
    if (!/^\s*[{[]/.test(text)) return parse(text, { maxAliasCount: 100_000, merge: true });
  }
}
function document(source: string) {
  try {
    const doc = object(decode(source));
    const version = typeof doc.openapi === "string" && /^3\.[01](?:\.\d+)?$/.test(doc.openapi);
    if ((version || doc.swagger === "2.0" || doc.swagger === 2) && doc.paths === object(doc.paths))
      return doc;
  } catch {}
}
export function openapi(source: string) {
  const doc = document(source),
    symbols: CodeSymbol[] = [],
    notes = new Set<string>();
  if (!doc) return { symbols, notes: ["OpenAPI document invalid or unsupported"] };
  const lines = new Map<string, number>();
  for (const [i, line] of source.split(/\r\n?|\n/).entries()) {
    const path = /^\s*["']?(\/[\w./{}-]{0,180})["']?\s*:/.exec(line)?.[1];
    if (path) lines.set(path, i + 1);
  }
  const walk: Walk = { doc, issues: new Set(), active: new Set(), remaining: 100000, chars: 8_388_608 };
  for (const [key, target] of Object.entries(object(doc.paths))) {
    if (--walk.remaining < 0 || walk.chars < 0 || symbols.length >= 1024) {
      notes.add(limited);
      break;
    }
    const path = route(key);
    if (path) endpoints(path, target, walk, symbols, notes, lines.get(key) ?? 1);
    else notes.add("OpenAPI unsafe or unsupported path withheld");
  }
  return { symbols, notes: [...notes] };
}
