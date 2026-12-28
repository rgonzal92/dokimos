import { mask, printable } from "../core/sanitize.ts";
import { object } from "./_auth.ts";

export const header =
  /^[ \t]*(?:#{1,6}[ \t]+)?\*{0,2}(?:acceptance criteria|expected behavior|expected result|requirements|definition of done)\*{0,2}[ \t]*(?::[ \t*]*|$)/im;
const next = /^[ \t]*(?:#{1,6}\s+|\*\*[^\n]+\*\*|[a-z][a-z ]*:|notes[ \t]*$)/im;
const code = /`{3,}|~{3,}|\{code[}:]/i;
const marker = /~~|\[jira (?:status|code)\] |\[jira unsupported\]/g;
const marks = new Set(["strong", "em", "link", "code", "strike"]);
const nested = new Set([
  "bulletList",
  "orderedList",
  "listItem",
  "blockquote",
  "panel",
  "table",
  "tableRow",
  "tableCell",
  "tableHeader",
]);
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
export function validContent(node: unknown, root = true, depth = 0): boolean {
  if (depth > 64) return false;
  if (!object(node)) return root && typeof node === "string" && !code.test(node);
  const { type, content = [], text, marks: styles = [] } = node;
  if (root) {
    if (type !== "doc") return false;
  } else if (type === "text")
    return (
      typeof text === "string" &&
      (printable(text) || /^ *$/.test(text)) &&
      Array.isArray(styles) &&
      styles.every((m) => object(m) && typeof m.type === "string" && marks.has(m.type))
    );
  else if (type === "hardBreak") return true;
  else if (type === "paragraph" || type === "heading") return Array.isArray(content) && content.every(object);
  else if (typeof type !== "string" || !nested.has(type)) return false;
  return Array.isArray(content) && content.every((child) => validContent(child, false, depth + 1));
}
function inline(node: unknown): string {
  if (typeof node === "string") return node;
  if (!object(node)) return "[jira unsupported]";
  if ((node.type === "text" || node.type === "hardBreak") && validContent(node, false)) return render(node);
  if (node.type === "status" && object(node.attrs)) {
    const label = node.attrs.text;
    if (typeof label === "string" && printable(label)) return `[jira status] ${label}`;
  }
  const content = typeof node.text === "string" && printable(node.text) ? node.text : "";
  return `[jira unsupported]${content}`;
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
  if (type === "listItem") return `- ${body}`;
  if (type === "codeBlock") return `${markCode(body, true)}\n`;
  return type === "tableRow" || type === "paragraph" ? `${body}\n` : body;
}
function render(node: unknown, depth = 0): string {
  if (depth > 64) throw new Error("Jira content is too deeply nested.");
  if (typeof node === "string") return markCode(node);
  if (Array.isArray(node)) return node.map((child) => render(child, depth + 1)).join("");
  if (!object(node)) return "";
  const { type, content, text, marks } = node;
  if (["paragraph", "heading", "taskItem", "decisionItem"].includes(String(type)) && Array.isArray(content))
    return `${type === "heading" ? "## " : ""}${content.map(inline).join("")}\n`;
  if (type === "text" && typeof text === "string") return decorated(text, marks);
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
function structured(doc: Record<string, unknown>, blocks: unknown[]) {
  const headings = blocks.flatMap((b, i) => (object(b) && b.type === "heading" ? [i] : []));
  const matches = headings.filter((i) => {
    const title = flatten(blocks[i]).trim();
    return header.exec(title)?.[0] === title;
  });
  const start = matches[0];
  if (start === undefined || matches.length !== 1) return;
  const end = headings.find((i) => i > start) ?? blocks.length;
  const valid = validContent({ ...doc, content: blocks.slice(start, end) });
  return {
    description: flatten([...blocks.slice(0, start), ...blocks.slice(end)]),
    body: flatten(blocks.slice(start + 1, end)),
    valid,
    ambiguous: false,
  };
}
export function section(node: unknown) {
  const text = flatten(node).replaceAll("\r\n", "\n");
  const ambiguous = Array.from(text.replaceAll("~~", "").matchAll(new RegExp(header, "gim"))).length > 1;
  if (ambiguous) return { description: "", body: text, valid: false, ambiguous };
  if (object(node) && Array.isArray(node.content)) {
    const result = structured(node, node.content);
    if (result) return result;
  }
  const head = typeof node === "string" ? header.exec(text) : null;
  if (!head) return { description: text, body: "", valid: false, ambiguous };
  const start = head.index + head[0].length;
  const body = text.slice(start).split(next, 1)[0] ?? "";
  const end = start + body.length;
  return {
    description: text.slice(0, head.index) + text.slice(end),
    body,
    valid: validContent(text.slice(0, end)),
    ambiguous,
  };
}
