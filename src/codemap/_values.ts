import ts from "typescript";
import { urlPath } from "../core/endpoints.ts";

export type Values = {
  checker: ts.TypeChecker;
  params: Map<string, string>;
  pageObject?: string;
  fixtures?: ReadonlyMap<string, ts.ClassLikeDeclaration>;
};

export function declared(node: ts.Node, checker: ts.TypeChecker) {
  const symbol = checker.getSymbolAtLocation(node);
  const target = symbol && symbol.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(symbol) : symbol;
  return target?.valueDeclaration;
}
function constant(node: ts.Expression, args: Values) {
  const decl = declared(node, args.checker);
  if (!decl || ts.isParameter(decl)) return ts.isIdentifier(node) ? (args.params.get(node.text) ?? "") : "";
  if (decl.getSourceFile() === node.getSourceFile() && decl.end > node.getStart()) return "";
  const fixed =
    ts.isPropertyAssignment(decl) ||
    (ts.isVariableDeclaration(decl) && !!(decl.parent.flags & ts.NodeFlags.Const));
  return fixed && decl.initializer && ts.isStringLiteralLike(decl.initializer) ? decl.initializer.text : "";
}
export function value(expression: ts.Expression | undefined, args: Values): string {
  if (!expression) return "";
  if (ts.isStringLiteralLike(expression)) return expression.text;
  if (ts.isIdentifier(expression) || ts.isPropertyAccessExpression(expression))
    return constant(expression, args);
  return "";
}

export function address(expression: ts.Expression | undefined, args: Values): string {
  if (!expression || !ts.isTemplateExpression(expression)) return value(expression, args);
  const spans = expression.templateSpans.map((s) => (value(s.expression, args) || "\0") + s.literal.text);
  const path = urlPath(expression.head.text + spans.join("")).replace(/^\0+(?=\/)/, "");
  const whole = path.split("/").every((part) => part === "\0" || !part.includes("\0"));
  return whole ? path.replaceAll("\0", ":id") : "";
}
