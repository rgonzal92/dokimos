import ts from "typescript";
import { conditional, emit, guard } from "./effects.ts";
import { routeInputs } from "./inputs.ts";
import {
  ancestors,
  issue,
  opening,
  properties,
  reference,
  type Scope,
  string,
  symbol,
  unwrap,
} from "./syntax.ts";

function routePath(node: ts.Node, path: string) {
  for (const parent of ancestors(node)) {
    if (path.startsWith("/") || ts.isFunctionLike(parent)) break;
    let prefix: ts.Node | undefined;
    if (
      ts.isJsxElement(parent) &&
      parent.openingElement !== node &&
      parent.openingElement.tagName.getText() === "Route"
    )
      prefix = properties(parent.openingElement).get("path");
    if (
      ts.isPropertyAssignment(parent) &&
      parent.name.getText() === "children" &&
      ts.isObjectLiteralExpression(parent.parent)
    )
      prefix = properties(parent.parent).get("path");
    if (prefix && !ts.isStringLiteralLike(prefix)) return "";
    if (prefix) path = `${string(prefix).replace(/\/+$/, "")}/${path}`;
  }
  return `/${path.split("/").filter(Boolean).join("/")}`;
}

function destination(value: ts.Node, scope: Scope, parent: string, depth = 0) {
  const view = unwrap(value);
  if (depth > 12) return issue(scope.owner, "limit: route branches past 12");
  if (ts.isConditionalExpression(view)) {
    guard(scope, view.condition);
    destination(view.whenTrue, conditional(scope, view.condition), parent, depth + 1);
    destination(view.whenFalse, conditional(scope, view.condition, true), parent, depth + 1);
    return;
  }
  if (ts.isBinaryExpression(view) && view.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken) {
    guard(scope, view.left);
    destination(view.right, conditional(scope, view.left), parent, depth + 1);
    return;
  }
  const target = ts.isJsxElement(view) ? view.openingElement : view;
  const name = opening(target) ? target.tagName : target;
  if (!/^[A-Z][\w.]*$/.test(name.getText()) || /^(Navigate|Redirect)$/.test(name.getText())) return;
  const ref = reference(name, scope.checker);
  const error = scope.missing.get(name.getText());
  if (error) issue(scope.owner, error);
  scope.owner.refs.push(["render", ref]);
  if (opening(target)) routeInputs(target, scope, parent);
  if (scope.when) emit(scope, view, "renders", ref.split("#").at(-1) ?? ref);
}
export function route(node: ts.Node, scope: Scope) {
  if (!ts.isObjectLiteralExpression(node) && !(opening(node) && node.tagName.getText() === "Route")) return;
  const fields = properties(node);
  const path = fields.get("path");
  const view = fields.get("component") ?? fields.get("Component") ?? fields.get("element");
  if (!path || !view) return;
  const url = ts.isStringLiteralLike(path) ? routePath(node, string(path)) : "";
  const item = symbol(url ? "route" : "route_gap", url || "unknown path", node);
  if (!url) issue(item, "limit: unresolved route path");
  destination(view, { ...scope, owner: item }, scope.owner.name);
  if (item.refs.some(([kind]) => kind === "render")) return item;
}
