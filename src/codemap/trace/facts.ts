import { type Effect, settingKey } from "../../core/models.ts";
import { accessCheck, describeEffect, describeRule } from "../../core/rules.ts";
import { isPrivate, shown, shownPattern } from "../../core/sanitize.ts";
import type { Lookup, Node } from "../../store/codemap/lookup.ts";
import { label, site } from "./paths.ts";

type Kind = "declaration" | "rule" | "prerequisite" | "condition" | "request" | "effect" | "display" | "link";
export type Fact = {
  kind: Kind;
  text: string;
  source: string;
  owner: Node;
  rule?: number;
  meaning?: unknown;
  subject?: string;
  required?: boolean;
};

function effectKind(e: Effect): Kind {
  if (e.action === "requests") return "request";
  if (["transition", "sets", "throws", "writes"].includes(e.action)) return "effect";
  if (["binds", "displays"].includes(e.action)) return "display";
  if (e.action === "reads" || accessCheck(e.when)) return "prerequisite";
  return e.when ? "condition" : "link";
}

function detail(n: Node, e: Effect): Fact {
  const [description, withheld] = describeEffect(e);
  const request = e.action === "requests" && /^(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)$/.test(e.value);
  const text = request
    ? `${e.value} ${shownPattern(e.subject)}${e.when && !withheld ? ` if ${e.when}` : ""}`
    : description;
  return {
    owner: n,
    kind: effectKind(e),
    text: `${label(n)} ${text}`,
    source: site(n, e.line),
    meaning: [e.action, e.subject, e.value, e.when, e.hidden],
  };
}

function condition(n: Node, kind: string, name: string): Fact[] {
  if (!["guard", "flag", "query_param", "storage_key"].includes(kind)) return [];
  const text = kind === "guard" ? describeRule("", "guard", name) : `${kind} ${shown(name)}`;
  const gate =
    kind !== "guard" || accessCheck(name) || n.kind === "route" || /blocks|refuses|redirects/.test(name);
  return [
    { owner: n, kind: gate ? "prerequisite" : "condition", text, source: site(n), meaning: [kind, name] },
  ];
}

function operation(n: Node) {
  const category = n.item.category;
  return n.kind === "operation" && ["query", "mutation", "subscription"].includes(category)
    ? ` [${category}]`
    : "";
}

export function facts(n: Node): Fact[] {
  const found: Fact[] = condition(n, n.kind, n.name);
  for (const [i, [field, rule, value]] of n.item.rules.entries()) {
    if (rule === "type") continue;
    const kind = rule === "authorize" ? "prerequisite" : "rule";
    found.push({
      owner: n,
      rule: i,
      kind,
      text: describeRule(field, rule, value),
      source: site(n),
      subject: `${field} ${rule}`,
      meaning: [field, rule, value],
    });
  }
  for (const [kind, name] of n.item.refs) found.push(...condition(n, kind, name));
  for (const e of n.item.effects) found.push(detail(n, e));
  if (n.kind === "operation")
    found.push({ owner: n, kind: "request", text: label(n) + operation(n), source: site(n) });
  return found;
}

function settings(nodes: Node[]) {
  const names = new Set<string>();
  for (const n of nodes) {
    for (const [kind, name] of n.item.refs)
      if (["flag", "storage_key", "query_param"].includes(kind)) names.add(name);
    for (const e of n.item.effects) if (settingKey(e)) names.add(settingKey(e));
  }
  return names;
}

export function concerns(map: Lookup, nodes: Node[]) {
  const sites = new Set<string>();
  for (const n of nodes) {
    sites.add(`${n.repo}:${n.path}:${n.line}`);
    if (n.item.ambiguous) map.gaps.add(`Ambiguous declaration at ${site(n)}`);
    if (n.item.reason) map.gaps.add(`${n.item.reason} at ${site(n)}`);
    for (const issue of n.item.issues) map.gaps.add(`${issue} at ${site(n)}`);
  }
  for (const w of map.warnings()) {
    const loc = `${w.repo}:${w.path}:${w.line}`;
    if (sites.has(loc)) {
      const target = w.target ? ` → ${shown(w.target)}` : "";
      map.gaps.add(
        `${isPrivate(w.reason) ? "Sensitive detail withheld" : w.reason} at ${shown(loc)}${target}`,
      );
    }
  }
}

export function chain(n: Node) {
  const kind = shown(n.kind);
  return `${kind} ${label(n)}${operation(n)} (${site(n)})`;
}

export function lines(nodes: Node[]) {
  return nodes.flatMap((n) => facts(n).map((f) => `${f.text} (${f.source})`));
}

export function declarations(map: Lookup, nodes: Node[], route: string): Fact[] {
  const locations = new Map<string, Node>();
  for (const n of nodes) {
    locations.set(`${n.repo}:${n.path}#${n.name}`, n);
    for (const name of settings([n])) locations.set(name, n);
    if (n.kind === "route") locations.set(label(n), n);
  }
  const selected: Fact[] = [];
  for (const d of map.claims) {
    const scope = d.general;
    if (scope && (!scope.include.includes(route) || scope.exclude.includes(route))) continue;
    const owner = locations.get(scope ? route : d.subject);
    if (owner && d.repo !== owner.repo) continue;
    if (owner)
      selected.push({
        kind: "declaration",
        owner,
        text: d.text,
        source: d.source,
        subject: d.id,
        required: d.required,
      });
  }
  return selected;
}
