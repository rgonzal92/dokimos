import ts from "typescript";
import { isPrivate } from "../core/sanitize.ts";
import { address, type Values } from "./_values.ts";

const verbs = /^(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)$/;
function pathOf(text: string) {
  const path = text
    .replace(/[?#].*$/, "")
    .replace(/^(?:[a-z]+:)?\/\/[^/]*/i, "")
    .replace(/^\*+(?=\/)/, "")
    .replace(/\*+/g, "{param}")
    .replace(/:id/g, "{param}");
  return /^\/[\w./{}-]+$/.test(path) && !path.endsWith("/graphql") && !isPrivate(path) ? path : "";
}
function pattern(node: ts.RegularExpressionLiteral) {
  const source = node.text.slice(1, node.text.lastIndexOf("/"));
  return source
    .replace(/^\^|\$$/g, "")
    .replaceAll("\\/", "/")
    .replace(/\((?:\?:)?([^()]*)\)/g, "$1")
    .replace(/(?:\\[dw]|\[[^\]]*\]|\.)[+*]/g, "{param}")
    .replaceAll("\\.", ".");
}

function compared(node: ts.Node) {
  const paths: string[] = [],
    methods: string[] = [],
    operations: string[] = [];
  function visit(item: ts.Node) {
    if (ts.isRegularExpressionLiteral(item)) paths.push(pattern(item));
    if (ts.isStringLiteralLike(item)) {
      const parent = item.parent;
      const equal = ts.isBinaryExpression(parent) && /^={2,3}$/.test(parent.operatorToken.getText());
      const other = equal ? (parent.left === item ? parent.right : parent.left).getText() : "";
      if (/\boperationName$/.test(other)) operations.push(item.text);
      else if (verbs.test(item.text)) methods.push(item.text);
      else paths.push(item.text);
    }
    ts.forEachChild(item, visit);
  }
  visit(node);
  return { paths: paths.map(pathOf).filter(Boolean), methods, operations };
}

export function waits(call: ts.CallExpression, method: string, args: Values): [string, string][] {
  const [target, handler] = call.arguments;
  if (!target) return [];
  if (/^(?:get|post|put|patch|delete|head)$/.test(method)) {
    const direct = /(?:^|\.)request$/.test(
      ts.isPropertyAccessExpression(call.expression) ? call.expression.expression.getText() : "",
    );
    const path = direct ? pathOf(address(target, args)) : "";
    return path ? [["api", `${method.toUpperCase()} ${path}`]] : [];
  }
  if (!/^(?:route|waitForRe(?:quest|sponse))$/.test(method)) return [];
  const literal = ts.isArrowFunction(target) || ts.isRegularExpressionLiteral(target);
  const found = literal
    ? compared(target)
    : { paths: [pathOf(address(target, args))], methods: [], operations: [] };
  const operations = handler ? [...found.operations, ...compared(handler).operations] : found.operations;
  const verb = found.methods.length === 1 ? found.methods[0] : "*";
  return [
    ...found.paths.filter(Boolean).map((path): [string, string] => ["api", `${verb} ${path}`]),
    ...operations.map((name): [string, string] => ["operation", name]),
  ];
}
