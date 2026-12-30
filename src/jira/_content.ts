import { mask, printable } from "../core/sanitize.ts";
import { object } from "./_auth.ts";

export const header =
  /^[ \t]*(?:#{1,6}[ \t]+)?\*{0,2}(?:acceptance criteria|expected behavior|expected result|requirements|definition of done)\*{0,2}[ \t]*(?::[ \t*]*|$)/im;
const next = /^[ \t]*(?:#{1,6}\s+|\*\*[^\n]+\*\*|[a-z][a-z ]*:|notes[ \t]*$)/im;
const code = /`{3,}|~{3,}|\{code[}:]/i;
const marker = /~~|\[jira (?:status|code)\] |\[jira unsupported\]/g;
function markCode(raw: string, block = false) {
  if (!block && !code.test(raw)) return raw;
  let closing = "";
  return raw
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((line) => {
      const content = line.trim().toLowerCase();
      if (closing === "{code}") {
        if (content.endsWith(closing)) closing = "";
      } else if (closing) {
        if (content.startsWith(closing) && !content.replaceAll(closing[0] ?? "", "")) closing = "";
      } else if (!block) {
        const opening = code.exec(content);
        if (!opening || (opening.index > 0 && !opening[0].startsWith("{"))) return line;
        closing = opening[0].startsWith("{") ? "{code}" : opening[0];
        if (content.slice(opening.index + opening[0].length).endsWith(closing)) closing = "";
      }
      return `[jira code] ${line}`;
    })
    .join("\n");
}
function inline(node: unknown, depth: number): string {
  if (typeof node === "string") return node;
  if (!object(node)) return "";
  const { type, attrs } = node;
  if (object(attrs)) {
    if (type === "status" && typeof attrs.text === "string" && printable(attrs.text))
      return `[jira status] ${attrs.text}`;
    if (type === "inlineCard" && typeof attrs.url === "string") return attrs.url;
    if (type === "mention" && typeof attrs.text === "string") return attrs.text;
    if (type === "emoji" && typeof attrs.shortName === "string")
      return typeof attrs.text === "string" ? attrs.text : attrs.shortName;
  }
  return render(node, depth);
}
function decorated(text: string, marks: unknown) {
  if (Array.isArray(marks) && marks.some((m) => object(m) && m.type === "strike"))
    return text
      .split("\n")
      .map((line) => `~~${line}~~`)
      .join("\n");
  return text;
}
function blockText(type: unknown, body: string) {
  if (type === "listItem" || type === "taskItem" || type === "decisionItem") return `- ${body.trimEnd()}\n`;
  if (type === "codeBlock") return `${markCode(body, true)}\n`;
  return type === "tableRow" || type === "paragraph" ? `${body}\n` : body;
}
function render(node: unknown, depth = 0): string {
  if (depth > 64) throw new Error("Jira content is too deeply nested.");
  if (typeof node === "string") return markCode(node);
  if (Array.isArray(node)) return node.map((child) => render(child, depth + 1)).join("");
  if (!object(node)) return "";
  const { type, content, text, marks } = node;
  if ((type === "paragraph" || type === "heading") && Array.isArray(content))
    return `${type === "heading" ? "## " : ""}${content.map((child) => inline(child, depth + 1)).join("")}\n`;
  if (typeof text === "string") return decorated(text, marks);
  if (type === "hardBreak") return "\n";
  return blockText(type, render(content, depth + 1));
}
export function flatten(node: unknown) {
  const text = render(node);
  const plain = text.replace(marker, "");
  if (plain === text) return text;
  const safe = mask(plain).split("\n");
  const lines = text.split("\n");
  if (safe.length !== lines.length) return "~~[masked]~~";
  return lines
    .map((line, i) => {
      const stripped = line.replace(marker, "");
      return stripped === line || stripped === safe[i] ? line : "~~[masked]~~";
    })
    .join("\n");
}
export function section(description: string) {
  const found = header.exec(description);
  if (!found) return "";
  return (description.slice(found.index + found[0].length).split(next, 1)[0] ?? "").trim();
}
