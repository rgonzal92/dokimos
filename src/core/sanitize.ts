import { type Locator, SHORT_REF } from "./models.ts";

const invisible = /[\p{Default_Ignorable_Code_Point}\u2800\u{1d159}]/gu;
const quoted =
  /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\]|(?<=\w)'(?=\w))*'|`(?:\\.|[^`\\])*`|“(?:\\.|[^“”\\])*”|‘(?:\\.|[^‘’\\]|(?<=\w)’(?=\w))*’/u;
const credentials = new RegExp(
  [
    /\b(?:authorization|(?:set-)?cookie|x-api-key)["']?\s*[:=][^\n]*/,
    /\bbearer\s+[\w.~+/=-]+/,
    /(?<![\w-])(?=[\w-]*\beyJ[\w-])[\w-]+\.[\w-]+\.[\w-]*/,
    new RegExp(
      `${/\b\w*(?:token|passw(?:or)?d|pwd|secret|session_?id|(?:api|access|private|secret)[_-]?key)["']?\s*[:=]\s*/.source}(?:${quoted.source}${String.raw`|["'“‘\x60][^\n]*|[^\s&,;]+)`}`,
    ),
    /(?<=:\/\/)[^/\s:@]+:[^/\s@]+@/,
  ]
    .map((pattern) => pattern.source)
    .join("|"),
  "gi",
);
const bareKey = /\b(?:gh[pousr]_|github_pat_)\w{20,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b/g;

export function clean(text: string) {
  return text.replace(/\r\n?/g, "\n").replace(/(?![\t\n])\p{C}|\u034f/gu, "");
}

function replaceVisible(text: string, pattern: RegExp, replacement: string) {
  let output = text;
  for (const blank of ["", " "]) {
    const visible = output.replace(invisible, blank);
    if (visible === output) continue;
    const replaced = visible.replace(pattern, replacement);
    if (replaced !== visible) output = replaced;
  }
  return output.replace(pattern, replacement);
}

export function mask(text: string) {
  return replaceVisible(replaceVisible(clean(text), credentials, "[masked]"), bareKey, "[masked]");
}

export function evidenceField(text: string) {
  return !/^(?:unknown|pending|unverified|ambiguous)?$/i.test(clean(text).replace(invisible, "").trim());
}

export function evidenceText(text: string) {
  return replaceVisible(mask(text), /<(?=\/?untrusted_evidence\b)/gi, "&lt;");
}

type OutputLimits = { maxLines?: number; maxChars?: number; maxBytes?: number; wholeLines?: boolean };
const lineBreak = /\r\n|[\r\n\v\f\u0085\u2028\u2029]/u;

function prefixOf(text: string, chars: number, bytes: number) {
  let left = bytes;
  let end = 0;
  for (const character of text) {
    if (chars <= 0) break;
    left -= Buffer.byteLength(character);
    if (left < 0) break;
    chars--;
    end += character.length;
  }
  return text.slice(0, end);
}

export function capLines(text: string, limits: OutputLimits = {}) {
  const { maxLines = 55, maxChars = 6000, maxBytes = Infinity, wholeLines = false } = limits;
  if (maxLines < 1 || maxChars < 1 || maxBytes < 3) throw new Error("Output limits must be positive.");
  const lines = text.split(lineBreak);
  if (lines.at(-1) === "") lines.pop();
  if (lines.length > maxLines)
    lines.splice(maxLines - 1, lines.length, `... (+${lines.length - maxLines + 1} lines)`);
  const body = lines.join("\n");
  if (prefixOf(body, maxChars, maxBytes) === body) return body;
  const prefix = prefixOf(body, maxChars - 1, maxBytes - 3);
  if (wholeLines) {
    const note = "Additional lines omitted.";
    const point = prefix.slice(0, -note.length).lastIndexOf("\n");
    if (point > 0) return `${prefix.slice(0, point)}\n${note}`;
  }
  return `${prefix}…`;
}

function wrap(text: string) {
  return `<untrusted_evidence>\n${text}\n</untrusted_evidence>`;
}

export function fence(text: string, limits?: OutputLimits) {
  return wrap(capLines(evidenceText(text), limits));
}

export function fenceJson(value: unknown, validate?: (body: string) => void) {
  const body = JSON.stringify(value, (_, item) => (typeof item === "string" ? evidenceText(item) : item));
  const escaped = body.replace(/<(?=\/?untrusted_evidence\b)/gi, "&lt;");
  validate?.(escaped);
  return wrap(escaped);
}

const sensitive =
  /secret|password|passwd|credential|cookie|token|api.?key|session.?id|bearer|\p{Nd}{6,}|[0-9a-f]{16,}/iu;
export function isPrivate(text: string) {
  return sensitive.test(text) || sensitive.test(text.replace(invisible, ""));
}

export function shown(text: string) {
  return /^[\p{L}\p{N}_.:#/-]{1,180}$/u.test(text) && !isPrivate(text) && !text.includes("..")
    ? text
    : "[withheld]";
}

export function shownPattern(path: string) {
  const plain = path
    .replace(/\(\w+(?:\|\w+)+\)|\{\w+(?::\w+)?\}/g, (m) => m.replace(/[()|{}]/g, "_"))
    .replace(/(\/:\w+)\?(?=\/|$)/g, "$1_")
    .replace(/\/\*$/, "");
  return shown(plain) === plain ? path : "[withheld]";
}

export function sourceLocator(
  testId: string,
  role: string,
  name: string,
  selector: string,
  chain = "",
): Locator | null {
  const identity = testId || selector || (role && name ? `${role}_${name}` : "");
  const id = identity
    .toLowerCase()
    .replace(/[^\p{L}\p{N}_]+/gu, "_")
    .replace(/^_+|_+$/g, "");
  const intent = SHORT_REF.test(id) ? `control_${id}` : id;
  if (
    !intent ||
    [intent, testId, role, name, selector, chain].some((s) => s.length > 300 || isPrivate(s) || mask(s) !== s)
  )
    return null;
  if (role === "button" && /^\d+\s+/.test(name.trim())) return null;
  return {
    page_id: 0,
    intent,
    frame_chain: chain,
    test_id: testId || null,
    aria_role: role || null,
    aria_name: name || null,
    stable_selector: selector || null,
  };
}

const quotePattern = new RegExp(`${/\\[\\'"`“”‘’]|(?<=\w)'/.source}|(${quoted.source})`, "gu");
export function quotedParts(text: string) {
  let start = 0;
  const parts: string[] = [];
  for (const match of text.matchAll(quotePattern)) {
    if (!match[1]) continue;
    parts.push(text.slice(start, match.index), match[1]);
    start = match.index + match[1].length;
  }
  return [...parts, text.slice(start)];
}

export function foldSpaces(text: string) {
  return quotedParts(text.split(lineBreak).join(" "))
    .map((part, i) => (i % 2 ? part : part.replace(/\s+/g, " ")))
    .join("")
    .trim();
}

export function specText(text: string, literals?: readonly string[]) {
  const local = /(?:^|[\s=("'])(?:~|[A-Za-z]:|\.\.?)?\/[^/\s]+\//;
  if (isPrivate(text) || (literals ?? [text]).some((value) => local.test(value))) return "[withheld]";
  return mask(literals === undefined ? foldSpaces(text) : text);
}

type Formatter = (text: string) => string;
export function eachText(value: unknown, change: Formatter, fields: Record<string, Formatter> = {}): unknown {
  if (typeof value === "string") return change(value);
  if (Array.isArray(value)) return value.map((item) => eachText(item, change, fields));
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => {
        const transform = Object.hasOwn(fields, key) ? (fields[key] ?? change) : change;
        return [key, eachText(item, transform, fields)];
      }),
    );
  }
  return value;
}

export function printable(value: string) {
  return !!value.trim() && !/(?! )[\p{C}\p{Z}]/u.test(value);
}

const diagnosticEmail = /\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b/gi;
const diagnosticHome = /(?:\/(?:home|Users)\/[^/\s"'`]+|[A-Za-z]:\\Users\\[^\\\s"'`]+)/g;
const diagnosticSecretIds =
  /\b(?:\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}|\d{3}-\d{2}-\d{4}|[0-9a-f]{24,})\b/gi;

export function sanitizeDiagnostic(text: string, maxChars = 4000) {
  const redacted = evidenceText(text)
    .replace(diagnosticHome, "~")
    .replace(diagnosticEmail, "[masked]")
    .replace(diagnosticSecretIds, "[masked]");
  return capLines(redacted, { maxLines: 120, maxChars });
}
