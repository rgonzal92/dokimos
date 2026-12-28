import ts from "typescript";
import * as v from "valibot";
import { urlPath } from "../../core/endpoints.ts";
import { effect } from "../../core/models.ts";
import { accessCheck, literal } from "../../core/rules.ts";
import { isPrivate, shown } from "../../core/sanitize.ts";
import { digest } from "../_files.ts";
import {
  ancestors,
  declaration,
  evidence,
  issue,
  line,
  opening,
  properties,
  reference,
  type Scope,
  string,
  unwrap,
} from "./syntax.ts";

function binary(item: ts.BinaryExpression, scope: Scope | undefined, depth: number): string {
  const op = item.operatorToken.getText();
  if (!/^(?:&&|\|\||\?\?|[!=]==?|[<>]=?)$/.test(op)) return "?";
  const left = expression(item.left, scope, depth),
    right = expression(item.right, scope, depth);
  const a = string(item.left) ? literal(string(item.left), right) : left;
  const b = string(item.right) ? literal(string(item.right), left) : right;
  if (a.length + b.length < 160) return `(${a} ${op} ${b})`;
  if (scope) issue(scope.owner, "limit: expression truncated at 160");
  return "?";
}
export function expression(node?: ts.Node, scope?: Scope, depth = 0): string {
  if (!node || depth >= 12) return "?";
  const item = unwrap(node);
  if (ts.isBinaryExpression(item)) return binary(item, scope, depth + 1);
  if (ts.isPrefixUnaryExpression(item) && item.operator === ts.SyntaxKind.ExclamationToken)
    return `!${expression(item.operand, scope, depth + 1)}`;
  if (ts.isCallExpression(item) && reads.test(item.expression.getText()))
    return `${item.expression.getText()}(${key(item)})`;
  const text = item.getText();
  return /^(?:[A-Za-z_][\w.]{0,79}|-?\d{1,4})$/.test(text) && !isPrivate(text) ? text : "?";
}
export function conditional(scope: Scope, test: ts.Node, inverse = false) {
  const value = ts.isCaseClause(test) ? "?" : expression(test, scope);
  const source = ts.isCaseClause(test)
    ? [test.parent.parent.expression.getText(), test.expression.getText()]
    : [test.getText()];
  const hidden = digest(JSON.stringify([scope.hidden, inverse, source])).slice(0, 16);
  let when = [scope.when, inverse ? `!(${value})` : value].filter(Boolean).join(" && ");
  if (when.length > 240 || source.some((text) => text.length > 240))
    issue(scope.owner, "limit: condition exceeds 240");
  if (when.length > 240) when = "?";
  const guard = unwrap(test);
  if (!ts.isPropertyAccessExpression(guard) || value === "?" || value.length > 64)
    return { ...scope, when, hidden };
  if (!inverse) scope.sites.add(guard);
  return { ...scope, when, hidden, guards: [...scope.guards, guard] };
}
export function emit(scope: Scope, node: ts.Node, action: string, subject: string, value = "", storage = "") {
  const { owner, when, binding } = scope;
  const hidden = when.replaceAll("??", "").includes("?") ? scope.hidden : "";
  const guards = hidden ? [] : scope.guards.map((g) => g.getText());
  for (const guard of scope.guards) scope.sites.delete(guard);
  owner.effects.push(
    v.parse(effect, { action, line: line(node), subject, value, when, hidden, binding, storage, guards }),
  );
}

function constant(node: ts.Node, checker: ts.TypeChecker) {
  const target = declaration(node, checker);
  const fixed =
    target &&
    (ts.isPropertyAssignment(target) ||
      (ts.isVariableDeclaration(target) && !!(target.parent.flags & ts.NodeFlags.Const)));
  const value = fixed && target.initializer ? unwrap(target.initializer) : undefined;
  return value && ts.isStringLiteralLike(value) ? value.text : undefined;
}
function pathParts(node: ts.Node, checker: ts.TypeChecker, depth = 0): string {
  if (depth >= 16) return "?";
  const part = (item: ts.Node) => pathParts(item, checker, depth + 1);
  if (ts.isStringLiteralLike(node)) return node.text;
  if (ts.isTemplateExpression(node))
    return node.head.text + node.templateSpans.map((s) => part(s.expression) + s.literal.text).join("");
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken)
    return part(node.left) + part(node.right);
  if (
    ts.isCallExpression(node) &&
    ["String", "encodeURIComponent"].includes(node.expression.getText()) &&
    node.arguments[0]
  )
    return part(node.arguments[0]);
  const known = constant(node, checker);
  if (known !== undefined) return known;
  if (ts.isPropertyAccessExpression(node)) node = node.name;
  return ts.isIdentifier(node) ? `{${node.text}}` : "{param}";
}
function address(node: ts.Node, checker: ts.TypeChecker) {
  const text = pathParts(node, checker).replace(/^\{\w+\}(?=\/)/, "");
  return urlPath(text);
}
function request(node: ts.CallExpression, method: string, scope: Scope) {
  const [url, options] = node.arguments;
  const text = url ? address(url, scope.checker) : "";
  const path =
    text &&
    text.length <= 98 &&
    /^\/[a-zA-Z][\w.-]*(?:\/(?:[\w.-]*|\{[\w]+\}))*$/.test(text) &&
    !isPrivate(text)
      ? text
      : "?";
  if (
    !method &&
    options &&
    ts.isObjectLiteralExpression(options) &&
    !options.properties.some(ts.isSpreadAssignment)
  ) {
    method = string(properties(options).get("method"));
  }
  const value = method ? method.toUpperCase() : options ? "?" : "GET";
  scope.owner.refs.push(["api", value === "?" ? path : `${value} ${path}`]);
  emit(scope, node, "requests", path, /^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)$/.test(value) ? value : "?");
}
export function call(node: ts.CallExpression, scope: Scope) {
  const { owner, checker } = scope;
  const called = node.expression.getText();
  if (settings(node, called, scope)) return;
  const method = /^(?:axios|http|client|api|apiClient)\.(get|post|put|patch|delete|head|options)$/i.exec(
    called,
  );
  if (called === "fetch" || method) return request(node, method?.[1] ?? "", scope);
  const target = declaration(node.expression, checker);
  if (
    target &&
    (ts.isFunctionDeclaration(target) ||
      ts.isVariableDeclaration(target) ||
      ts.isPropertyAccessExpression(target))
  ) {
    const ref = reference(node.expression, checker);
    owner.refs.push([/^use\w*Store$/.test(called) ? "store" : "call", ref]);
    emit(
      scope,
      node,
      "calls",
      ref.split("#").at(-1) ?? called,
      node.arguments
        .slice(0, 6)
        .map((n) => expression(n))
        .join(", "),
    );
  }
}

export function handler(value: ts.Node) {
  if (ts.isArrowFunction(value) && ts.isCallExpression(value.body)) return value.body.expression;
  return value;
}
export function render(node: ts.Node, scope: Scope) {
  if (!opening(node)) return;
  const { owner, checker } = scope;
  const tag = node.tagName.getText();
  if (/^[A-Z]/.test(tag) && !["Routes", "Route"].includes(tag)) {
    const ref = reference(node.tagName, checker);
    owner.refs.push(["render", ref]);
    emit(scope, node, "renders", ref.split("#").at(-1) ?? tag);
  }
  for (const [key, value] of properties(node)) {
    if (!/^on[A-Z]/.test(key)) continue;
    const target = handler(value);
    if (declaration(target, checker)) owner.refs.push(["event", reference(target, checker)]);
    emit(scope, node, "event", `${shown(tag)}.${key}`, expression(target));
  }
}
const reads =
  /^(?:(?:window\.)?(?:localStorage|sessionStorage)\.getItem|readSetting|getSetting|settings\.get|useFeatureFlag|useFlag|hasPermission)$/;
const writes =
  /^(?:(?:window\.)?(?:localStorage|sessionStorage)\.setItem|writeSetting|setSetting|settings\.set)$/;
function key(node: ts.CallExpression) {
  const text = string(node.arguments[0]);
  return /^[\w.-]{1,80}$/.test(text) && !isPrivate(text) ? text : "?";
}
export function guard(scope: Scope, node: ts.Node) {
  const text = node.getText().trim().replace(/\s+/g, " ");
  evidence(scope, node, "guard", text.length <= 240 ? `(${text})` : "(?)");
}
function settings(node: ts.CallExpression, name: string, scope: Scope) {
  const subject = key(node);
  const write = writes.test(name);
  const storage = /^(?:window\.)?((?:local|session)Storage)\./.exec(name)?.[1] ?? "";
  if (subject !== "?") {
    if (/(?:^|\.)(use(?:Feature)?Flag|isEnabled|hasFeature|isFeatureEnabled)$/i.test(name))
      evidence(scope, node, "flag", subject);
    if (/^(?:params|searchParams|query|.*URLSearchParams\([^)]*\))\.get$/i.test(name))
      evidence(scope, node, "query_param", subject);
    if (!write && storage && reads.test(name)) evidence(scope, node, "storage_key", subject);
  }
  if (accessCheck(`${name}(`)) guard(scope, node);
  if (write || reads.test(name)) {
    if (
      write &&
      storage &&
      [...ancestors(node)].some(
        (p) => ts.isCallExpression(p) && p.expression.getText().endsWith(".addInitScript"),
      )
    )
      return true;
    const value = write ? expression(node.arguments[1]) : scope.binding;
    emit(scope, node, write ? "writes" : "reads", subject, value, storage);
    return true;
  }
  return false;
}
export function behavior(node: ts.Node, scope: Scope) {
  if (ts.isIfStatement(node)) guard(scope, node.expression);
  if (
    ts.isBinaryExpression(node) &&
    /^[!=]==?$/.test(node.operatorToken.getText()) &&
    accessCheck(node.getText())
  )
    guard(scope, node);
  if (ts.isVariableDeclaration(node) && node.initializer && ts.isBinaryExpression(node.initializer))
    emit(scope, node, "binds", expression(node.name), expression(node.initializer));
  if (ts.isJsxExpression(node) && ts.isJsxElement(node.parent) && node.expression) {
    const value = expression(node.expression);
    if (value !== "?") emit(scope, node, "displays", value);
  }
  if (ts.isThrowStatement(node)) emit(scope, node, "throws", "error");
  if (ts.isReturnStatement(node) && node.expression) {
    const value = expression(node.expression);
    if (value !== "?") emit(scope, node, "returns", value);
  }
  if (
    ts.isCallExpression(node) &&
    /^set(?!Timeout|Immediate|Interval)[A-Z]\w*$/.test(node.expression.getText())
  )
    emit(scope, node, "sets", expression(node.expression), expression(node.arguments[0]));
}
