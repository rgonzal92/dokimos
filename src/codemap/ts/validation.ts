import ts from "typescript";
import { isPrivate } from "../../core/sanitize.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { bound, settled } from "../_limits.ts";
import { declaration, properties, type Scope, string, unwrap } from "./syntax.ts";

type Rules = CodeSymbol["rules"];
function field(node: ts.Node, scope: Scope): string {
  const parts = node.getText().split(".");
  const key = parts.at(-1);
  if (!key || ["status", "statusCode", "readyState"].includes(key) || isPrivate(key)) return "";
  while (ts.isPropertyAccessExpression(node)) node = node.expression;
  const target = declaration(node, scope.checker);
  if (!target || scope.changed.has(target)) return "";
  if (ts.isParameter(target) || (ts.isBindingElement(target) && ts.isParameter(target.parent.parent)))
    return key === "length" ? (parts.at(-2) ?? "") : key;
  if (ts.isVariableDeclaration(target) && target.initializer && ts.isCallExpression(target.initializer)) {
    const [arg] = target.initializer.arguments;
    if (arg && /^(Number|parseInt|parseFloat)$/.test(target.initializer.expression.getText())) {
      const input = declaration(arg, scope.checker);
      if (input && ts.isParameter(input)) return key;
    }
  }
  return "";
}
function comparison(node: ts.BinaryExpression, scope: Scope, rules: Rules, refused: boolean) {
  const op = node.operatorToken.getText();
  for (const reverse of [false, true]) {
    const limit = (reverse ? node.left : node.right).getText();
    const term = field(reverse ? node.right : node.left, scope);
    const kind = bound(op, refused, reverse);
    if (term && kind && /^-?(\d{1,15}|\d*\.\d{1,9})$/.test(limit)) rules.push([term, kind, limit]);
  }
}
function required(node: ts.Node, scope: Scope, rules: Rules, refused = false, depth = 0) {
  if (depth >= 24) return;
  const test = unwrap(node);
  if (ts.isPrefixUnaryExpression(test) && test.operator === ts.SyntaxKind.ExclamationToken)
    return required(test.operand, scope, rules, !refused, depth + 1);
  if (ts.isBinaryExpression(test)) {
    if (test.operatorToken.getText() === (refused ? "||" : "&&")) {
      required(test.left, scope, rules, refused, depth + 1);
      required(test.right, scope, rules, refused, depth + 1);
    } else comparison(test, scope, rules, refused);
  }
  if (!refused && ts.isCallExpression(test) && test.arguments.length === 1 && test.arguments[0]) {
    const input = field(test.arguments[0], scope);
    if (!input) return;
    const name = test.expression.getText();
    if (/^Number\.is(?:Safe)?Integer$/.test(name)) rules.push([input, "int", ""]);
    else if (/^\/\^.*\$\/[a-z]*\.test$/.test(name)) rules.push([input, "regex", name.slice(0, -5)]);
  }
}
function refused(node: ts.Statement, validator: boolean) {
  const last = ts.isBlock(node) ? node.statements.at(-1) : node;
  if (!last) return false;
  if (ts.isThrowStatement(last))
    return /^(?:new\s+)?[\w.]*?(?:Error|Exception)\s*\(/.test(last.expression.getText());
  if (!ts.isReturnStatement(last) || !last.expression) return false;
  if (validator && last.expression.kind === ts.SyntaxKind.FalseKeyword) return true;
  return /^(?:toast\.error|(?:set|show)\w*Error)\s*\(["'`].+\s/.test(last.expression.getText());
}
export function validation(node: ts.Node, scope: Scope) {
  const fn = ts.isVariableDeclaration(node) ? node.initializer : node;
  if (!fn || !ts.isFunctionLike(fn) || !("body" in fn) || !fn.body) return;
  for (const param of fn.parameters) typed(param, scope);
  const validator =
    !!(fn.type && ts.isTypePredicateNode(fn.type)) ||
    /^(?:(?:is|has)?[vV]alid|validate)(?:[A-Z]|$)/.test(scope.owner.name);
  const rules: Rules = [];
  if (ts.isBlock(fn.body)) blockRules(fn.body, scope, rules, validator);
  else if (validator) required(fn.body, scope, rules);
  scope.owner.rules.push(...settled(rules));
}
function blockRules(body: ts.Block, scope: Scope, rules: Rules, validator: boolean) {
  for (const stmt of body.statements) {
    if (ts.isReturnStatement(stmt)) {
      if (stmt.expression && validator) required(stmt.expression, scope, rules);
      break;
    }
    if (ts.isIfStatement(stmt)) {
      if (!refused(stmt.thenStatement, validator)) break;
      required(stmt.expression, scope, rules, true);
      if (stmt.elseStatement) break;
    }
  }
}

function choices(owner: CodeSymbol, field: string, values: string[]) {
  if (!field || isPrivate(field) || values.includes("")) return;
  const unique = new Set(values.map((v) => v.replaceAll("|", "\u001f")));
  if (unique.size > 1) owner.rules.push([field, "enum", [...unique].join("|")]);
}
function typed(param: ts.ParameterDeclaration, scope: Scope) {
  if (!param.type) return;
  const keys = ts.isObjectBindingPattern(param.name) ? param.name.elements : [param];
  for (const key of keys) {
    const field = ts.isBindingElement(key) ? (key.propertyName ?? key.name) : key.name;
    const type = scope.checker.getTypeAtLocation(key.name);
    if (!type.isUnion()) continue;
    const required = type.types.filter(
      (member) => !(member.flags & (ts.TypeFlags.Null | ts.TypeFlags.Undefined)),
    );
    if (required.every((member) => member.isStringLiteral()))
      choices(
        scope.owner,
        field.getText(),
        required.map((member) => member.value),
      );
  }
}
export function offered(node: ts.Node, owner: CodeSymbol) {
  if (!ts.isJsxOpeningElement(node) || node.tagName.getText() !== "select") return;
  const labels: string[] = [];
  for (const child of node.parent.children) {
    if (ts.isJsxText(child) && !child.text.trim()) continue;
    if (!ts.isJsxElement(child) || child.openingElement.tagName.getText() !== "option") return;
    const value = properties(child.openingElement).get("value");
    if (value && ts.isStringLiteralLike(value) && !value.text) continue;
    const [label] = child.children;
    if (child.children.length !== 1 || !label || !ts.isJsxText(label)) return;
    labels.push(label.text.trim().replace(/\s+/g, " "));
  }
  const props = properties(node);
  choices(owner, string(props.get("name") ?? props.get("aria-label") ?? props.get("id")), labels);
}
