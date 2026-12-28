import ts from "typescript";
import { isPrivate, shown } from "../../core/sanitize.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { ancestor } from "./controls.ts";
import { line, type Opening, opening, properties, string } from "./syntax.ts";

function formId(node: Opening) {
  if (node.attributes.properties.some(ts.isJsxSpreadAttribute)) return "";
  const props = properties(node);
  const form = ancestor(node, "form");
  if (!props.has("form") && form?.attributes.properties.some(ts.isJsxSpreadAttribute)) return "";
  const id = string(props.has("form") ? props.get("form") : form && properties(form).get("id"));
  return shown(id) === id ? id : "";
}
function limit(key: string, node: ts.Node, date: boolean) {
  const text = string(node) || node.getText();
  if (key === "pattern") return string(node);
  if (key === "type") return ["number", "email", "url"].includes(text) ? string(node) : "";
  if (key === "step" && text === "any") return string(node);
  if (!["step", "min", "max"].includes(key)) return "";
  if (date && key !== "step") {
    if (!/^\d{4}-\d\d-\d\d$/.test(text) || !Number.isFinite(Date.parse(text))) return "";
    return new Date(text).toISOString().slice(0, 10) === text ? text : "";
  }
  return /^-?(?:\d+|\d*\.\d+)(?:[eE][+-]?\d+)?$/.test(text) ? text : "";
}
function required(value: ts.Node) {
  if (ts.isStringLiteralLike(value) || value.kind === ts.SyntaxKind.TrueKeyword) return "";
  if (ts.isJsxAttribute(value.parent) && !value.parent.initializer) return "";
  return `if ${value.getText().trim().replace(/\s+/g, " ")}`;
}
function numeric(
  owner: CodeSymbol,
  field: string,
  key: string,
  value: ts.Node,
  date: boolean,
  node?: Opening,
) {
  if (node && node.tagName.getText() !== "input") return;
  const bound = node ? limit(key, value, date) : /^(min|max|pattern)$/.test(key) ? value.getText() : "";
  if (bound && !isPrivate(bound) && !isPrivate(field))
    owner.rules.push([field, !node && key === "pattern" ? "regex" : key, bound]);
}
function controls(owner: CodeSymbol, field: string, props: Map<string, ts.Node>, node?: Opening) {
  const start = owner.rules.length;
  const lengths: number[] = [];
  const date = string(props.get("type")) === "date";
  for (const [key, raw] of props) {
    const value = ts.isObjectLiteralExpression(raw) ? properties(raw).get("value") : raw;
    if (!value || value.kind === ts.SyntaxKind.FalseKeyword) continue;
    if (key === "required") owner.rules.push([field, key, required(value)]);
    else if (key === "minLength" || key === "maxLength") {
      lengths.push(owner.rules.length - start);
      const text = string(value) || value.getText();
      owner.rules.push([field, key.slice(0, 3), isPrivate(text) || isPrivate(field) ? "?" : text]);
    } else numeric(owner, field, key, value, date, node);
  }
  if (owner.rules.length > start)
    owner.control_rules.push([start, owner.rules.length, lengths, "", node ? formId(node) : ""]);
}
export function fields(node: ts.Node, owner: CodeSymbol) {
  if (opening(node)) {
    const props = properties(node);
    let name = string(props.get("name")) || string(props.get("id"));
    if (!name && node.tagName.getText() === "input") name = `input:${line(node)}`;
    if (name) controls(owner, name, props, node);
  }
  if (ts.isCallExpression(node) && /(?:^|\.)register$/.test(node.expression.getText())) {
    const [name, options] = node.arguments;
    if (string(name) && options && ts.isObjectLiteralExpression(options))
      controls(owner, string(name), properties(options));
  }
}
