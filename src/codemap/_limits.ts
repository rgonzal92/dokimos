import type { CodeSymbol } from "../store/codemap/types.ts";

const comparisons = new Map([
  ["<", { mirror: ">", accepted: "LessThan", refused: "min" }],
  [">", { mirror: "<", accepted: "GreaterThan", refused: "max" }],
  ["<=", { mirror: ">=", accepted: "max", refused: "GreaterThan" }],
  [">=", { mirror: "<=", accepted: "min", refused: "LessThan" }],
]);

export function bound(op: string, refused: boolean, reverse = false) {
  const comparison = comparisons.get(op);
  if (!comparison) return;
  const direction = reverse ? comparisons.get(comparison.mirror) : comparison;
  return refused ? direction?.refused : direction?.accepted;
}

export function settled(rules: CodeSymbol["rules"]) {
  const unique = new Map<string, CodeSymbol["rules"][number] | null>();
  for (const rule of rules) {
    const key = JSON.stringify([rule[0], rule[1]]);
    const previous = unique.get(key);
    unique.set(key, previous === undefined || previous?.[2] === rule[2] ? rule : null);
  }
  return [...unique.values()].filter((rule) => rule !== null);
}
