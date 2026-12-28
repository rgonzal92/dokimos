import type { Effect } from "./models.ts";
import { evidenceText, isPrivate, shown, shownPattern } from "./sanitize.ts";

const quoted = /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`/g;
const permissionCall = /(?:\w+\.)*(?:can(?:[A-Z]\w*)?|(?:use|has)Permissions?|has(?:Any)?Roles?|isAdmin\w*)/;
const access = new RegExp(String.raw`\b${permissionCall.source}\(`);
const fields = new Set(
  "role roles permission permissions scope status state type kind mode plan tier level".split(" "),
);
const address =
  /(?<![\w-])(?:(?:[\w-]+\.)+(?:com|net|org|io|dev|app|cloud|biz|gov|edu|ai|internal|intranet|corp|local|lan|localdomain|localhost|example|invalid)|(?:[\w-]+\.){2,}(?:test|home|private|info|co|uk|de|fr|nl|eu|us|ca|au|nz|jp|cn|br|es|se|ch|pl|ru|kr|sg|za|ie|dk|fi|cz|pt|mx)|(?:(?!v\d)[a-z][a-z-]*\d+|db|sql|srv|server|host|cache|redis|mail|smtp|ldap|vpn|proxy)(?:\.[\w-]+){2,}|\d{1,3}(?:\.\d{1,3}){3}|ip(?:-\d{1,3}){4})(?![\w-]|\.\w)/i;
const route = /^\/(?:[A-Za-z][\w-]{0,39}(?:\/:?[A-Za-z][\w-]{0,39}){0,5}\/?)?$/;
const verb = /^(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)$/;

function matchesCall(call: string, pattern: string) {
  const i = pattern.indexOf("*");
  return i < 0
    ? call === pattern
    : call.length >= pattern.length - 1 &&
        call.startsWith(pattern.slice(0, i)) &&
        call.endsWith(pattern.slice(i + 1));
}

export function accessCheck(condition: string, helpers: readonly string[] = []) {
  if (/\b(?:roles?|permissions?)\b/i.test(condition) || access.test(condition)) return true;
  if (!helpers.length) return false;
  const words = condition.replace(quoted, "");
  for (const call of words.matchAll(/(?<![\w$.])([A-Za-z_$][\w$]*)\(/g)) {
    if (helpers.some((pattern) => matchesCall(call[1] ?? "", pattern))) return true;
  }
  return false;
}

export function literal(content: string, field = "", permission = false) {
  const name = field.split(".").at(-1)?.toLowerCase() ?? "";
  const special = (name === "pathname" && route.test(content)) || (name === "method" && verb.test(content));
  const plain =
    /^(?:[A-Za-z][\w.-]{0,39})?$/.test(content) && (permission || (fields.has(name) && !contact(content)));
  return (special || plain) && !isPrivate(content) ? `"${content}"` : "?";
}

const span = /(?<![\d(])(?<!\d[ ).-])(0|[1-9]\d{0,8})( - |-)([1-9]\d{0,8})(?![ ().-]{0,3}\d)/g;
const clock = /(?<![\w.:\]-])(?:[01]?\d|2[0-3]):[0-5]\d(?![\w.:-])/g;
function range(match: string, start: string, separator: string, end: string) {
  const low = Number(start),
    high = Number(end);
  if (low >= high || (high > 99999 && (high % 1000 || (low > 1 && low < 1000)))) return match;
  const years = low >= 1900 && high < 2100;
  const follows = low % 50 === 1 && high % 50 === 0;
  return separator !== "-" || years || low % 10 === 0 || follows ? "" : match;
}

function withoutChoiceColons(text: string) {
  const words = text.split(" ");
  let depth = 0;
  return words
    .filter((word, i) => {
      if (word === "?" && i > 0) depth++;
      const before = words[i - 1] ?? "?";
      const next = words[i + 1];
      if (word !== ":" || depth <= Number(before === "?") || !next || next.startsWith(":")) return true;
      depth--;
      return false;
    })
    .join(" ");
}

export function readable(value: string) {
  const text = value.trim().replace(/\s+/g, " ");
  if (
    text.length > 4000 ||
    isPrivate(text.replace(span, range)) ||
    (text.match(/"/g)?.length ?? 0) % 2 ||
    evidenceText(text) !== text
  )
    return null;
  const plain = withoutChoiceColons(text.replace(clock, "0").replaceAll(" + ", " "));
  return /^[\p{L}\p{N}_ .?!,()/&|<>="[\]-]{1,520}$/u.test(plain) ? text : null;
}

const permissionArg = new RegExp(String.raw`\b${permissionCall.source}\((?:[^()]*,)?\s*$`);
function quote(value: string, offset: number, text: string, authorize: boolean) {
  const before = text.slice(Math.max(0, offset - 200), offset);
  const end = offset + value.length;
  const after = text.slice(end, end + 200);
  const item = value.slice(1, -1);
  if (authorize || permissionArg.test(before)) return literal(item, "", true);
  if (/\bpathname\.(?:startsWith|endsWith|includes)\(\s*$/.test(before)) return literal(item, "pathname");
  const field = /([\w.]+)\)?\s*[!=]==?\s*$/.exec(before) || /^\s*[!=]==?\s*\(?([\w.]+)/.exec(after);
  return field ? literal(item, field[1]) : "?";
}

function describeGuard(text: string) {
  const wrapped = text.startsWith("(") && text.endsWith(")");
  const condition = readable(wrapped ? text.slice(1, -1) : text);
  return condition ? `${wrapped ? "checks " : ""}${condition}` : "condition withheld";
}

const actions = new Set(
  "event transition calls sets reads writes renders binds displays requests handles throws returns".split(
    " ",
  ),
);
export function describeEffect(
  effect: Pick<Effect, "action" | "subject" | "value" | "when">,
): [string, boolean] {
  const { action, subject, value, when } = effect;
  if (!actions.has(action)) throw new Error("Invalid effect.");
  const detail = [action, subject, value, when && `if ${when}`].filter(Boolean).join(" ");
  const checked =
    action === "requests" && shownPattern(subject) === subject
      ? detail.replace(subject, subject.replace(/[()|{}]/g, "_"))
      : detail;
  return readable(checked)
    ? [detail.trim().replace(/\s+/g, " "), false]
    : ["condition or effect withheld", true];
}

const day = /(?<!\d)(?:\d{4}([.-])\d\d\1\d\d|\d\d?([.-])\d\d?\2(?:19|20)\d\d)(?!\d)/g;
function contact(text: string) {
  return address.test(text) || /\d(?:[ ().-]{0,3}\d){6,}/.test(text.replace(day, "").replace(span, range));
}

const ambiguousChoice = /^(?:true|false|-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)$/;
export function choice(value: unknown) {
  if (typeof value === "string")
    return ambiguousChoice.test(value) ? JSON.stringify(value) : value.includes('"') ? undefined : value;
  if (typeof value === "boolean" || (typeof value === "number" && Number.isFinite(value)))
    return String(value);
}
function choices(value: string) {
  const values = value.split("|");
  if (values.includes("")) return "";
  const safe = new Set(
    values.map((item) =>
      item.length <= 200 &&
      item.trim() === item &&
      (!item.includes('"') ||
        (item.startsWith('"') && item.endsWith('"') && ambiguousChoice.test(item.slice(1, -1)))) &&
      !/[\p{C}\p{Zl}\p{Zp}]/u.test(item) &&
      readable(item) &&
      !contact(item)
        ? item
        : "?",
    ),
  );
  const result = [...safe].join("|");
  return result !== "?" && readable(result) ? result : "";
}

const escaped = /\\x([0-9a-f]{2})|\\u00([0-9a-f]{2})|\\(\W)|\[\\?([.-])\]/gi;
const octets = /(?<![\d{,\\])\d{1,3}(?:\\\.|\[\.\])\d{1,3}(?!\d)/;
function namesHost(text: string) {
  const plain = text.replace(escaped, (_, x, u, sym, sep) =>
    x || u ? String.fromCharCode(Number.parseInt(x || u, 16)) : sym || sep,
  );
  const general = /(?:\[[^\]]*\]|\\\w|\.(?=[*+?{]))(?:\{[\d,]*\}|[*+?]+)*/g;
  const normalized = plain.replace(general, octets.test(text) ? "1" : " ");
  return address.test(normalized.replace(/[()^$?*+]/g, ""));
}

function pattern(field: string, text: string) {
  if (isPrivate(text) || !/^[\w .?+*^$|(){}\\[\],/-]{1,120}$/.test(text)) return "[withheld]";
  const body = text.replace(/^\/(.*)\/[a-z]*$/, "$1").replaceAll("(?:", "(");
  if (namesHost(body)) return "[withheld]";
  const fixed = body.replace(/(?<!\\)[()^$]/g, "").split("|");
  if (!fixed.every((part) => /^(?:[\w ,/.-]|\\\W)*\w(?:[\w ,/.-]|\\\W)*$/.test(part))) return text;
  const exact = body.startsWith("^") && body.endsWith("$");
  const values = fixed.map((part) => part.replace(/\\(\W)/g, "$1"));
  return values.some((item) => contact(item) || (exact && literal(item, field) === "?"))
    ? "[withheld]"
    : text;
}

const numeric = /^-?(?:\d+|\d*\.\d+)(?:[eE][+-]?\d+)?$/;
const phrase = /^\w+(?:\.\w+)*(?: (?:[+-] )?\w+(?:\.\w+)*){1,7}$/;
const plainTypes = new Set(["", "true", "false", "String", "Int", "Boolean", "Float", "ID"]);
export function describeRule(field: string, kind: string, value: string) {
  const label = field.length <= 80 && phrase.test(field) && !isPrivate(field) ? field : shown(field);
  if (["min", "max", "step"].includes(kind) && numeric.test(value) && readable(value.replaceAll("+", "")))
    return `${label} ${kind} ${value}`;
  if (kind === "regex" || kind === "pattern") {
    const plain = value.endsWith('"') ? value.replace(/^@?"*|"*$/g, "") : value;
    return `${label} ${kind} ${pattern(field, plain)}`;
  }
  if (kind === "enum") return `${label} enum ${choices(value) || "condition withheld"}`;
  const text = value.replace(quoted, (match, offset) => quote(match, offset, value, kind === "authorize"));
  if (kind === "guard") return describeGuard(text.trim());
  if (kind === "authorize")
    return text === "required"
      ? "authorization required"
      : `authorization required: ${readable(text) || "condition withheld"}`;
  const detail = `${label} ${shown(kind)}`;
  if (!text || ((kind === "required" || kind === "optional") && plainTypes.has(text))) return detail;
  return `${detail} ${readable(text) || "condition withheld"}`;
}
