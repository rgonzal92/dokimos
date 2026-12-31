import { hash } from "node:crypto";
import type { Fact } from "./facts.ts";

export const identityConflict = "Plan comparison unavailable. Conflicting rule identities need review.";
const kinds = ["declaration", "rule", "prerequisite", "request", "effect", "condition", "display"];
export function fingerprint(...parts: unknown[]) {
  return hash("sha256", JSON.stringify(parts)).slice(0, 16);
}

export function variant(base: string, index: number) {
  return index ? fingerprint(base, index) : base;
}

function entry(fact: Fact) {
  const { owner, source, kind, text, meaning, subject, rule } = fact;
  const place = `${owner.repo}:${owner.path}#${owner.name}`.replace(/_L\d+_C\d+\b/g, "");
  const control =
    rule === undefined ? undefined : owner.item.control_rules.find(([a, b]) => a <= rule && rule < b);
  const unit =
    control && rule !== undefined && control[2].includes(rule - control[0]) ? "length" : control?.[3];
  const stable = subject ?? text.replace(/-?\d+(?:\.\d+)?|[<>]=?/g, "~");
  const id = fingerprint(kind, place, stable, control?.[4]);
  const digest = unit ? fingerprint(meaning ?? text, unit) : fingerprint(meaning ?? text);
  return { kind, text, id, digest, source };
}

type Item = ReturnType<typeof entry> & { also?: string[] };
type Group = { route: string; facts: Fact[] };

function grouped(groups: Group[]) {
  const unique = new Map<string, { item: Item; route: string; base: string }>();
  const versions = new Map<string, number>();
  for (const { facts, route } of groups) {
    for (const fact of facts) {
      if (fact.kind === "link") continue;
      const item = entry(fact);
      const key = item.id + item.digest;
      const first = unique.get(key);
      if (first) {
        if (route && route !== first.route && !first.item.also?.includes(route)) {
          first.item.also ??= [];
          first.item.also.push(route);
        }
        continue;
      }
      const n = versions.get(item.id) ?? 0;
      versions.set(item.id, n + 1);
      const base = item.id;
      item.id = variant(base, n);
      unique.set(key, { item, route, base });
    }
  }
  return [...unique.values()].sort((a, b) => kinds.indexOf(a.item.kind) - kinds.indexOf(b.item.kind));
}

export function obligations(pages: Group[], general: Fact[]) {
  const ranked = grouped([...pages, { route: "", facts: general }]);
  const omitted: Record<string, number> = {};
  for (const {
    item: { kind },
  } of ranked.slice(150))
    omitted[kind] = (omitted[kind] ?? 0) + 1;
  const visible = ranked.slice(0, 150);
  const list = (route: string) => visible.filter((row) => row.route === route).map((row) => row.item);
  const bases = Object.fromEntries(visible.map(({ item, base }) => [item.id, base]));
  return { list, omitted, bases: Object.keys(bases).length === visible.length ? bases : null };
}
