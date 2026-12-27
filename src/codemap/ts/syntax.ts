import ts from "typescript";
import * as v from "valibot";
import { codeSymbol } from "../../core/models.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { relative } from "./compiler.ts";

export type Opening = ts.JsxOpeningElement | ts.JsxSelfClosingElement;
export function opening(node: ts.Node): node is Opening {
  return ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node);
}
export function unwrap(node: ts.Node): ts.Node {
  while (
    ts.isParenthesizedExpression(node) ||
    ts.isAsExpression(node) ||
    ts.isNonNullExpression(node) ||
    ts.isSatisfiesExpression(node) ||
    (ts.isJsxExpression(node) && node.expression)
  ) {
    node = node.expression ?? node;
  }
  return node;
}
export function string(node?: ts.Node) {
  return node && ts.isStringLiteralLike(node) ? node.text : "";
}
export function properties(node: Opening | ts.ObjectLiteralExpression) {
  const result = new Map<string, ts.Node>();
  const fields = opening(node) ? node.attributes.properties : node.properties;
  for (const item of fields) {
    if (ts.isJsxAttribute(item) || ts.isPropertyAssignment(item)) {
      result.set(string(item.name) || item.name.getText(), unwrap(item.initializer ?? item.name));
    } else if (ts.isShorthandPropertyAssignment(item)) result.set(item.name.text, item.name);
  }
  return result;
}
export function line(node: ts.Node) {
  return node.getSourceFile().getLineAndCharacterOfPosition(node.getStart()).line + 1;
}
export function symbol(kind: string, name: string, at: ts.Node | number): CodeSymbol {
  return v.parse(codeSymbol, { kind, name, line: typeof at === "number" ? at : line(at) });
}

export function declaration(node: ts.Node, checker: ts.TypeChecker) {
  let target = checker.getSymbolAtLocation(node);
  if (!target) return;
  if (target.flags & ts.SymbolFlags.Alias) target = checker.getAliasedSymbol(target);
  return target.valueDeclaration;
}

export function reference(node: ts.Node, checker: ts.TypeChecker) {
  let target = declaration(node, checker);
  if (target && ts.isExportAssignment(target)) {
    const expr = unwrap(target.expression);
    const wrapped = ts.isCallExpression(expr) || ts.isNewExpression(expr) ? expr : undefined;
    const arg = wrapped && ts.isNewExpression(wrapped) ? wrapped.expression : wrapped?.arguments?.[0];
    if (arg && ts.isIdentifier(arg)) target = declaration(arg, checker) ?? target;
  }
  if (!target) return node.getText();
  const name = ts.isPropertyAccessExpression(target)
    ? target.name.text
    : (ts.getNameOfDeclaration(target)?.getText() ?? "default");
  if (target.getSourceFile() === node.getSourceFile()) return name;
  return `${relative(target.getSourceFile().fileName)}#${name}`;
}

export function* ancestors(node: ts.Node) {
  for (let parent = node.parent; parent; parent = parent.parent) yield parent;
}
function ownerKind(name: string, value: ts.Node, exported: boolean) {
  let kind = "function";
  if (name.endsWith("Store")) kind = "store";
  else if (/^[A-Z]/.test(name)) kind = "component";
  else if (/^use[A-Z]/.test(name) || name.endsWith("Schema")) kind = "symbol";
  else if (!ts.isFunctionLike(value)) {
    if (!exported) return;
    kind = "value";
  }
  return kind;
}
export function ownerOf(node: ts.Node) {
  if (!ts.isVariableDeclaration(node) && !ts.isFunctionDeclaration(node) && !ts.isClassDeclaration(node))
    return;
  if (node.name && !ts.isIdentifier(node.name)) return;
  const name = node.name?.text ?? "default";
  const value = ts.isVariableDeclaration(node) ? node.initializer : node;
  if (!value) return;
  const statement = ts.isVariableDeclaration(node) ? node.parent.parent : node;
  const exported =
    ts.canHaveModifiers(statement) &&
    ts.getModifiers(statement)?.some((m) => m.kind === ts.SyntaxKind.ExportKeyword);
  const kind = ownerKind(name, value, !!exported);
  if (!kind) return;
  const item = symbol(kind, name, node.name ?? node);
  item.exported = !!exported;
  item.end_line = node.getSourceFile().getLineAndCharacterOfPosition(node.end).line + 1;
  if (name.startsWith("use")) item.aliases.push(name.slice(3));
  if (ts.isFunctionLike(value)) item.parameters = value.parameters.map((p) => p.name.getText());
  return item;
}
export function issue(owner: CodeSymbol, text: string) {
  if (!owner.issues.includes(text)) owner.issues.push(text);
}
export type Scope = {
  owner: CodeSymbol;
  changed: Set<ts.Declaration>;
  checker: ts.TypeChecker;
  facts: Set<string>;
  missing: Map<string, string>;
  guards: ts.Node[];
  sites: Set<ts.Node>;
  results: CodeSymbol[];
  when: string;
  hidden: string;
  binding: string;
};

export function evidence(scope: Scope, node: ts.Node, kind: string, name: string, category = "") {
  const { owner, results, facts } = scope;
  const key = `${kind} ${name}`;
  if (!facts.has(key)) {
    const item = symbol(kind, name, node);
    item.category = category;
    facts.add(key);
    results.push(item);
  }
  owner.refs.push([kind, name]);
}
