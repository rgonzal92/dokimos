import ts from "typescript";
import { urlPath } from "../core/endpoints.ts";
import { isPrivate, mask, sourceLocator } from "../core/sanitize.ts";
import type { Spec } from "../store/codemap/types.ts";
import { safePageObject } from "../store/page-objects.ts";
import { address, declared, type Values, value } from "./_values.ts";
import { waits } from "./_waits.ts";

function roleName(node: ts.Expression | undefined, args: Values) {
  if (!node || !ts.isObjectLiteralExpression(node)) return "";
  for (const property of node.properties) {
    if (property.name?.getText() !== "name") continue;
    if (ts.isPropertyAssignment(property)) return value(property.initializer, args);
    if (ts.isShorthandPropertyAssignment(property)) return args.params.get("name") ?? "";
  }
  return "";
}
function origin(call: ts.CallExpression, args: Values) {
  if (!ts.isPropertyAccessExpression(call.expression)) return;
  let root = call.expression.expression;
  const frames: string[] = [];
  while (ts.isCallExpression(root)) {
    if (!ts.isPropertyAccessExpression(root.expression) || root.expression.name.text !== "frameLocator")
      return;
    const frame = value(root.arguments[0], args);
    if (!frame || frame.includes(">>")) return;
    frames.unshift(frame);
    root = root.expression.expression;
  }
  const tab = root.getText().replace(/^this\.page$/, "page");
  if (/^[a-zA-Z_$][\w$]*$/.test(tab)) return { tab, frame: frames.join(" >> ") };
}
function locator(call: ts.CallExpression, method: string, args: Values, frame: string) {
  const first = value(call.arguments[0], args);
  if (!first) return null;
  if (method === "getByRole") return sourceLocator("", first, roleName(call.arguments[1], args), "", frame);
  if (method === "getByTestId") return sourceLocator(first, "", "", "", frame);
  if (method === "getByLabel") return sourceLocator("", "textbox", first, "", frame);
  const test = /^\[data-testid=["']?([\w .:-]+?)["']?\]$/.exec(first)?.[1];
  if (method === "locator" && test) return sourceLocator(test, "", "", "", frame);
  if (method === "locator" && /^#[\w-]+$/.test(first)) return sourceLocator("", "", "", first, frame);
  return null;
}

function memberOf(node: ts.Expression, { checker, fixtures }: Values) {
  if (!ts.isPropertyAccessExpression(node)) return;
  const owner = fixtures?.get(node.expression.getText());
  if (!owner) return declared(node.name, checker);
  const found = checker.getTypeAtLocation(owner).getProperty(node.name.text)?.valueDeclaration;
  return found &&
    ts.isPropertyDeclaration(found) &&
    found.initializer &&
    ts.isArrowFunction(found.initializer)
    ? found.initializer
    : found;
}
function heldLocator(call: ts.CallExpression, args: Values) {
  if (!ts.isPropertyAccessExpression(call.expression)) return;
  const held = call.expression.expression;
  const decl = memberOf(held, args);
  if (!decl || !ts.isPropertyDeclaration(decl) || !ts.isClassLike(decl.parent)) return;
  if (decl.initializer) return ts.isCallExpression(decl.initializer) ? decl.initializer : undefined;
  const name = `this.${decl.name.getText()}`;
  for (const step of decl.parent.members.find(ts.isConstructorDeclaration)?.body?.statements ?? []) {
    const set = ts.isExpressionStatement(step) ? step.expression : undefined;
    if (set && ts.isBinaryExpression(set) && set.left.getText() === name && ts.isCallExpression(set.right))
      return set.right;
  }
}
function bodyOf(args: Values, call: ts.CallExpression) {
  const decl = args.checker.getResolvedSignature(call)?.declaration ?? memberOf(call.expression, args);
  if (
    decl &&
    (ts.isMethodDeclaration(decl) ||
      ts.isFunctionDeclaration(decl) ||
      ts.isFunctionExpression(decl) ||
      ts.isArrowFunction(decl))
  )
    return decl;
  return;
}
function bindings(decl: ts.SignatureDeclaration, call: ts.CallExpression, args: Values) {
  const result = new Map<string, string>();
  for (const [i, param] of decl.parameters.entries()) {
    const given = call.arguments[i] ?? param.initializer;
    const val = value(given, args) || address(given, args);
    if (val) result.set(param.name.getText(), val);
  }
  return result;
}
function destination(address: string) {
  const path = urlPath(address);
  return /^\/(?!\/)/.test(path) && !isPrivate(path) && mask(path) === path ? path : "";
}
type Visit = {
  result: Spec;
  tabs: Map<string, string>;
  checker: ts.TypeChecker;
  read: (body: ts.Node) => ts.CallExpression[];
  left: number;
};
function modified(node: ts.Node, bound: Map<string, string>) {
  if (
    ts.isBinaryExpression(node) &&
    node.operatorToken.kind >= ts.SyntaxKind.FirstAssignment &&
    node.operatorToken.kind <= ts.SyntaxKind.LastAssignment
  ) {
    bound.delete(node.left.getText());
  }
  ts.forEachChild(node, (n) => modified(n, bound));
}
function interpolated(node: ts.Node): boolean {
  return ts.isTemplateExpression(node) || !!ts.forEachChild(node, interpolated);
}
function follow(state: Visit, call: ts.CallExpression, args: Values, depth: number) {
  const decl = bodyOf(args, call);
  if (!decl?.body || depth >= 6) return false;
  const bound = bindings(decl, call, args);
  modified(decl.body, bound);
  const before = state.result.clicks.length;
  const nested = state.read(decl.body);
  const parent = decl.parent.kind === ts.SyntaxKind.PropertyDeclaration ? decl.parent.parent : decl.parent;
  const name = ts.isClassLike(parent) ? parent.name?.text : args.pageObject;
  const linked = safePageObject(name) && !interpolated(call);
  for (const sub of nested) {
    const pageObject = linked && !interpolated(sub) ? name : "";
    handle(
      state,
      sub,
      { checker: state.checker, params: bound, pageObject, fixtures: args.fixtures },
      depth + 1,
    );
  }
  if (state.result.clicks.length - before > 1) state.result.clicks.length = before;
  return true;
}
function loose(options: ts.Expression | undefined) {
  if (!options || !ts.isObjectLiteralExpression(options)) return true;
  return options.properties.some(
    (p) =>
      ts.isSpreadAssignment(p) ||
      (p.name?.getText() === "exact" &&
        (!ts.isPropertyAssignment(p) || p.initializer.kind !== ts.SyntaxKind.TrueKeyword)),
  );
}
function linkClick(state: Visit, target: ts.Expression, args: Values, depth: number) {
  if (
    ts.isPropertyAccessExpression(target) &&
    ts.isCallExpression(target.expression) &&
    ts.isPropertyAccessExpression(target.expression.expression) &&
    target.expression.expression.name.text === "getByRole"
  ) {
    const owner = origin(target.expression, args);
    if (!owner) return;
    const control = locator(target.expression, "getByRole", args, owner.frame);
    if (control?.aria_role === "link" && control.aria_name) {
      if (depth > 0 && !loose(target.expression.arguments[1]))
        state.result.clicks.push([control.aria_name, args.pageObject ?? ""]);
      state.tabs.delete(owner.tab);
    }
  }
}
function visit(state: Visit, tab: string, address: string, pageObject = "") {
  const route = destination(address);
  state.tabs.set(tab, route);
  if (route) state.result.visits.push([route, pageObject]);
}
function forget(state: Visit, tab?: string) {
  if (tab && state.tabs.has(tab)) state.tabs.delete(tab);
  else state.tabs.clear();
}
function handle(state: Visit, call: ts.CallExpression, args: Values, depth: number) {
  if (--state.left < 0) return;
  const target = call.expression;
  const method = ts.isPropertyAccessExpression(target) ? target.name.text : target.getText();
  const receiver = ts.isPropertyAccessExpression(target) && target.expression.getText();
  if (!/^(?:this\.)?page$/.test(String(receiver)) && follow(state, call, args, depth)) return;
  const url = address(call.arguments[method === "visit" ? 1 : 0], args);
  state.result.apis.push(...waits(call, method, args));
  const owner = origin(call, args);
  if (method === "goto" && owner) return visit(state, owner.tab, url, args.pageObject);
  if (method === "visit" || method === "start") return visit(state, "page", url);
  if (method === "click") linkClick(state, target, args, depth);
  if (/^(?:goBack|goForward|goto|gotoDetails|navigate|open|next)$/.test(method)) {
    forget(state, owner?.tab);
  }
  if (owner) remember(state, call, method, args, owner);
  else hold(state, call, args);
}
function remember(
  state: Visit,
  call: ts.CallExpression,
  method: string,
  args: Values,
  owner: { tab: string; frame: string },
) {
  const route = state.tabs.get(owner.tab) ?? "";
  const control = locator(call, method, args, owner.frame);
  if (control) state.result.controls.push([route, control]);
}
function hold(state: Visit, call: ts.CallExpression, args: Values) {
  const held = heldLocator(call, args);
  const source = held && origin(held, args);
  if (source && ts.isPropertyAccessExpression(held.expression))
    remember(state, held, held.expression.name.text, args, source);
}

export function navigation(
  result: Spec,
  calls: ts.CallExpression[],
  checker: ts.TypeChecker,
  read: Visit["read"],
  fixtures?: Values["fixtures"],
) {
  const state: Visit = { result, tabs: new Map(), checker, read, left: 2000 };
  for (const call of calls) handle(state, call, { checker, params: new Map(), fixtures }, 0);
}
