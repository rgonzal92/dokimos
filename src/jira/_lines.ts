import { foldSpaces, mask, quotedParts } from "../core/sanitize.ts";
import { header } from "./_content.ts";

const prefix = /^(?:[-*•]|[0-9]+[.)])\s+/;
const unclear =
  /\?|\[masked\]|\[jira |\b(?:ignore|disregard|override)\b.*\b(?:instructions?|prompts?|rules?)\b|\b(?:acli|curl|sudo|bash|powershell|wget|TBD|TODO)\b|^(?:execute|run|install|download|approve)\b|https?:\/\/|javascript:|<script|`|~~|\$[({]|^(?:#|\/\/|\$)/i;
function normalize(line: string) {
  const text = foldSpaces(line).replace(prefix, "");
  return text.slice(0, 1).toLowerCase() + text.slice(1);
}
export function criterion(line: string) {
  const clean = mask(line.trim()),
    expected = clean.replace(prefix, "");
  return { expected, normalized: normalize(clean).replace(/\.$/, ""), clear: !unclear.test(expected) };
}
const number = /(?<![\w+−-])(?<!\d,)[+−-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)\b/g;
const state = new Map(
  Object.entries({
    unchecked: "checked",
    off: "on",
    collapsed: "expanded",
    closed: "open",
    deselected: "selected",
  }),
);
const terms = new Map(
  Object.entries({
    "at least": ">=",
    "at most": "<=",
    "greater than": ">",
    "more than": ">",
    "less than": "<",
    "fewer than": "<",
  }),
);
const bound = new RegExp(`(\\b(?:${[...terms.keys()].join("|")})|[<>]=?) *([$£€]?)(${number.source})`);
function expand(text: string) {
  return text
    .replaceAll("≥", ">=")
    .replaceAll("≤", "<=")
    .replace(number, (v) => v.replaceAll(",", "").replace("−", "-").replace(/^\+/, ""))
    .replace(/\b(can)(?:not|['’]t)\b/gi, "$1 not")
    .replace(/\b(w)on['’]t\b/gi, "$1ill not")
    .replace(/\b(do|does|did|is|are|was|were|should|must|could|would|has|have|had)n['’]t\b/gi, "$1 not");
}
function statement(line: string) {
  const parts = quotedParts(normalize(line).replace(/[ .,:;!?…]+$/, ""));
  let seen = false;
  return parts
    .map((value, i) => {
      if (i % 2) return value;
      let text = expand(value);
      if (!i && !text.includes(","))
        text = text.replace(/^((?:if|when|unless|while)\b .*?\b(?:select|choose|pick) option \d+) /i, "$1, ");
      if (seen) return text;
      return text.replace(
        /\b((?:do )?(?:not|never) |don['’]t )?(show|display|hide) (?:(?:the|an?) )?/i,
        (_, negated: string | undefined, verb: string) => {
          seen = true;
          return (verb.toLowerCase() === "hide") !== !!negated ? "hide " : "show ";
        },
      );
    })
    .join("");
}
function conditions(text: string) {
  const spans: [number, number][] = [];
  for (const match of text.matchAll(/\b(?:if|when|unless|while)\b[^,]*/g)) {
    if (match.index !== 0 || match[0].length !== text.length)
      spans.push([match.index, match.index + match[0].length]);
    else {
      const state = /\b(?:is|are|be) (?:not )?(?!not )\S+ /.exec(text);
      if (state) spans.push([0, state.index + state[0].length]);
    }
  }
  return spans;
}
function unquoted(parts: string[]) {
  return parts.map((part, i) => (i % 2 ? "_".repeat(part.length) : part)).join("");
}
function outcome(raw: string) {
  const body = expand(raw.replace(number, "#"))
    .replace(/\b(?:do )?(?:not|never)\s+/g, "")
    .replace(/\bdoes ([a-z]+)\b/g, "$1s")
    .replace(/\b(?:show|hide)\b/g, "show")
    .replace(/\b(?:visible|hidden)\b/g, "visible")
    .replace(/\b(?:disable|enable)(d?)\b/g, "enable$1");
  const text = quotedParts(body)
    .map((part, i) =>
      i % 2
        ? part
        : part.replace(/\b(is|are|be) (\w+)\b/g, (all, verb: string, word: string) =>
            state.has(word) ? `${verb} ${state.get(word)}` : all,
          ),
    )
    .join("");
  return text.replace(/\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b/g, "#");
}
function subject(line: string) {
  const parts = quotedParts(line.toLowerCase()).map((part, i) =>
    i % 2 ? `${part[0]}${part.slice(1, -1).trim().replace(/\s+/g, " ")}${part.at(-1)}` : part,
  );
  const text = parts.join("");
  const segments: string[] = [];
  let start = 0;
  for (const [begin, end] of conditions(unquoted(parts))) {
    segments.push(outcome(text.slice(start, begin)), text.slice(begin, end));
    start = end;
  }
  return segments.join("") + outcome(text.slice(start));
}
type End = { sign: number; whole: string; fraction: string; tie: number; line: string };
type Group = { lower: End[]; upper: End[] };
function endpoint(raw: string, op: string, line: string): End {
  const [whole = "", fraction = ""] = raw.replace(/^-0*|^0+/, "").split(".");
  const sign = /[1-9]/.test(raw) ? (raw.startsWith("-") ? -1 : 1) : 0;
  return {
    line,
    whole,
    fraction: fraction.replace(/0+$/, ""),
    sign,
    tie: op === ">" ? 1 : op === "<" ? -1 : 0,
  };
}
function compare(a: End, b: End) {
  if (a.sign !== b.sign) return a.sign - b.sign;
  if (a.whole.length !== b.whole.length) return a.sign * (a.whole.length - b.whole.length);
  if (a.whole !== b.whole) return a.whole < b.whole ? -a.sign : a.sign;
  if (a.fraction !== b.fraction) return a.fraction < b.fraction ? -a.sign : a.sign;
  return a.tie - b.tie;
}
function limits(line: string, groups: Map<string, Group>) {
  const parts = quotedParts(line).map((part, i) => (i % 2 ? part : part.toLowerCase()));
  const raw = unquoted(parts),
    text = parts.join("");
  const spans = conditions(raw);
  spans.push([raw.length, raw.length]);
  let start = 0;
  for (const [begin, end] of spans) {
    const hit = bound.exec(raw.slice(start, begin));
    if (hit?.[1] && hit[3]) {
      const pos = start + hit.index;
      const key = JSON.stringify([text.slice(0, pos).trimEnd(), hit[2], text.slice(pos + hit[0].length)]);
      const group: Group = groups.get(key) ?? { lower: [], upper: [] };
      const op = terms.get(hit[1]) ?? hit[1];
      const side = op.startsWith(">") ? group.lower : group.upper;
      side.push(endpoint(hit[3], op, line));
      groups.set(key, group);
      return;
    }
    start = end;
  }
}
function incompatible(groups: Map<string, Group>) {
  const disputed = new Set<string>();
  for (const { lower, upper } of groups.values()) {
    const min = lower.sort(compare).at(-1),
      max = upper.sort(compare)[0];
    if (!min || !max) continue;
    for (const a of lower) if (compare(a, max) > 0) disputed.add(a.line);
    for (const b of upper) if (compare(b, min) < 0) disputed.add(b.line);
  }
  return disputed;
}
export function conflicts(lines: string[]) {
  const byLine = new Map(lines.map((line) => [line, statement(line)]));
  const groups = new Map<string, Group>();
  const totals = new Map<string, number>();
  const subjects = new Map<string, string>();
  for (const text of new Set(byLine.values())) {
    const key = subject(text);
    subjects.set(text, key);
    totals.set(key, (totals.get(key) ?? 0) + 1);
    limits(text, groups);
  }
  const impossible = incompatible(groups);
  const disputed = new Set<string>();
  for (const [line, text] of byLine)
    if ((totals.get(subjects.get(text) ?? "") ?? 0) > 1 || impossible.has(text)) disputed.add(line);
  return disputed;
}
export function prose(site: string, key: string, description: string, comments: string) {
  const lines = new Map<string, string>();
  for (const [part, text] of Object.entries({ description, comment: comments })) {
    if (header.test(text.replaceAll("~~", ""))) return {};
    text.split("\n").forEach((line, i) => {
      if (line.trim()) lines.set(foldSpaces(line), `${site} ${key} ${part} line ${i + 1}`);
    });
  }
  const disputed = conflicts([...lines.keys()]);
  return Object.fromEntries([...lines].filter(([line]) => !disputed.has(line) && !unclear.test(line)));
}
