import { isPrivate } from "../../core/sanitize.ts";
import type { Fact } from "./facts.ts";

type Seed = { case: string; value: string; measure: string; status: "UNCONFIRMED" };
type Siblings = Map<string, string>;
function seed(name: string, value = "", measure = ""): Seed {
  return { case: name, value, measure, status: "UNCONFIRMED" };
}

function number(value: string) {
  const match = /^(-?)(\d{0,15})(?:\.(\d{1,9}))?(?:[Ee]([+-]?\d{1,2}))?$/.exec(value);
  if (!match || (!match[2] && !match[3]) || isPrivate(value)) return;
  const [, sign = "", whole = "", part = "", exp = "0"] = match;
  const scale = part.length - Number(exp);
  if (scale > 9 || whole.length + Number(exp) > 15) return;
  const units = BigInt(sign + whole + part) * 10n ** BigInt(Math.max(0, -scale));
  return { units, scale: Math.max(0, scale) };
}

function decimal(units: bigint, scale: number) {
  if (!scale) return String(units);
  const digits = (units < 0n ? -units : units).toString().padStart(scale + 1, "0");
  return `${(units < 0n ? "-" : "") + digits.slice(0, -scale)}.${digits.slice(-scale)}`;
}

function measure(group: Siblings, units: bigint, scale: number) {
  const type = group.get("type");
  if (type === "number" || group.has("step") || group.has("int") || units < 0n || scale) return "value";
  return type || ["regex", "pattern", "email", "url"].some((k) => group.has(k))
    ? "length"
    : "value or length";
}

function bounds(lower: boolean, value: string, group: Siblings, unit?: string): Seed[] {
  const direction = lower ? -1 : 1;
  const day = /^\d{4}-\d\d-\d\d$/.test(value) ? Date.parse(value) : NaN;
  const at = lower ? "min" : "max",
    outside = lower ? "below" : "above";
  if (Number.isFinite(day) && new Date(day).toISOString().startsWith(value)) {
    const date = seed(at, value, "date");
    if (value === "0001-01-01" || value === "9999-12-31") return [date];
    const neighbor = seed(outside, new Date(day + direction * 86400000).toISOString().slice(0, 10), "date");
    return lower ? [neighbor, date] : [date, neighbor];
  }
  return numericBounds({ lower, direction, at, outside }, value, group, unit);
}
function numericBounds(
  { lower, direction, at, outside }: { lower: boolean; direction: number; at: string; outside: string },
  value: string,
  group: Siblings,
  unit?: string,
): Seed[] {
  const limit = number(value);
  if (!limit) return [];
  const kind = unit ?? measure(group, limit.units, limit.scale);
  const step = kind === "value" ? number(group.get("step") ?? "") : undefined;
  const stride = step && step.units > 0n ? step : { units: 1n, scale: 0 };
  const scale = Math.max(limit.scale, stride.scale);
  const past =
    limit.units * 10n ** BigInt(scale - limit.scale) +
    BigInt(direction) * stride.units * 10n ** BigInt(scale - stride.scale);
  const boundary = seed(at, decimal(limit.units, limit.scale), kind);
  if (kind === "length" && past < 0n) return [boundary];
  const beyond = seed(outside, decimal(past, scale), past < 0n ? "value" : kind);
  return lower ? [beyond, boundary] : [boundary, beyond];
}

function suggestions(rule: string, value: string, group: Siblings): Seed[] {
  if (rule === "required") return [seed("empty")];
  if (["regex", "pattern", "url", "email"].includes(rule))
    return [seed("match", "text that fits the pattern"), seed("fail", "text that breaks the pattern")];
  if (rule === "min" || rule === "max") return bounds(rule === "min", value, group);
  if (rule === "Length" || rule === "InclusiveBetween") {
    const [low = "", high = ""] = value.split(",").map((s) => s.trim());
    const unit = rule === "Length" ? "length" : "value";
    return [...bounds(true, low, group, unit), ...bounds(false, high, group, unit)];
  }
  if (["GreaterThan", "LessThan"].includes(rule) && number(value)) return [seed("limit", value, "value")];
  if (rule === "when") {
    const match = / (>=?|<=?) (\S+)$/.exec(value);
    if (match) return bounds(match[1] === ">=" || match[1] === "<", match[2] ?? "", group, "value");
  }
  return [];
}

function enumValues(text: string) {
  const values = text.split(" enum ")[1]?.split("|") ?? [];
  const safe = values.filter((v) => !isPrivate(v) && v !== "?" && v !== "condition withheld");
  const named = safe.slice(0, 20).map((v) => seed(`valid:${v}`, v));
  if (safe.length > 20) named.push(seed("overflow", `${safe.length - 20} more listed values`));
  if (named.length && values.length === safe.length) named.push(seed("invalid", "a value outside the list"));
  return named;
}

export function seeds({ rule: index, owner, text }: Fact) {
  if (index === undefined || text.includes("[withheld]")) return [];
  const { rules, control_rules } = owner.item;
  const current = rules[index];
  if (!current) return [];
  const [field, rule, value] = current;
  const [start, end, lengths, type] = control_rules.find(([a, b]) => index >= a && index < b) ?? [
    0,
    rules.length,
    [] as number[],
    "",
  ];
  const siblings: Siblings = new Map();
  for (const [name, key, v] of rules.slice(start, end)) if (name === field) siblings.set(key, v);
  if (type) siblings.set("type", type);
  if (lengths.includes(index - start)) return suggestions(rule, value, new Map([["type", "text"]]));
  return rule === "enum" ? enumValues(text) : suggestions(rule, value, siblings);
}
