import ts from "typescript";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { relative } from "./compiler.ts";
import { emit } from "./effects.ts";
import { declaration, issue, line, reference, type Scope, symbol, unwrap } from "./syntax.ts";

function lazy(call: ts.CallExpression) {
  const callback = call.parent;
  if (!ts.isArrowFunction(callback) || !ts.isCallExpression(callback.parent)) return false;
  return /^(?:React\.)?lazy$/.test(callback.parent.expression.getText());
}
function dynamic(node: ts.CallExpression, scope: Scope) {
  const [source] = node.arguments;
  if (!source || !ts.isStringLiteralLike(source)) {
    const failure = symbol("unresolved", `dynamic import L${line(node)}`, node);
    failure.reason = "nonliteral import";
    scope.results.push(failure);
    return;
  }
  const imported = scope.checker.getSymbolAtLocation(source);
  const target = imported && scope.checker.getExportsOfModule(imported).find((s) => s.name === "default");
  const decl = target?.valueDeclaration;
  if (!decl) {
    if (lazy(node)) issue(scope.owner, "unresolved component import");
    return;
  }
  const ref = ts.isExportAssignment(decl)
    ? assignment(decl, scope)
    : (ts.getNameOfDeclaration(decl)?.getText() ?? "default");
  const full = ref.includes("#") ? ref : `${relative(decl.getSourceFile().fileName)}#${ref}`;
  const render = lazy(node);
  scope.owner.refs.push([render ? "render" : "import", full]);
  if (render) emit(scope, node, "renders", ref);
}
function assignment(decl: ts.ExportAssignment, scope: Scope) {
  const value = unwrap(decl.expression);
  if (ts.isIdentifier(value)) return reference(value, scope.checker);
  if (ts.isCallExpression(value) && value.arguments[0]) {
    const name = value.expression.getText();
    const arg = value.arguments[0];
    if (ts.isIdentifier(arg)) {
      if (!/^(?:(?:React\.)?memo|observer)$/.test(name))
        issue(scope.owner, "wrapped component, permission unverified");
      return reference(arg, scope.checker);
    }
  }
  return "default";
}
export function commonOwner(node: ts.Node): CodeSymbol | undefined {
  if (!ts.isBinaryExpression(node) || node.operatorToken.kind !== ts.SyntaxKind.EqualsToken) return;
  if (!ts.isFunctionLike(node.right)) return;
  const key = /^(?:module\.)?exports(?:\.(\w+))?$/.exec(node.left.getText());
  if (!key) return;
  const name = key[1] ?? "default";
  const item = symbol(/^[A-Z]/.test(name) ? "component" : "function", name, node.left);
  item.exported = true;
  item.end_line = node.getSourceFile().getLineAndCharacterOfPosition(node.end).line + 1;
  item.parameters = node.right.parameters.map((param) => param.name.getText());
  return item;
}
export function binding(node: ts.Node, scope: Scope) {
  if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword)
    return dynamic(node, scope);
  if (!ts.isIdentifier(node)) return;
  const target = declaration(node, scope.checker);
  const error = scope.missing.get(node.text);
  if (!target && error) issue(scope.owner, error);
  if (!target || target.getSourceFile() === node.getSourceFile() || !ts.isVariableDeclaration(target)) return;
  const parent = node.parent;
  if ((ts.isCallExpression(parent) && parent.expression === node) || ts.isJsxOpeningLikeElement(parent))
    return;
  if (ts.isPropertyAccessExpression(parent) && parent.name === node) return;
  if (target.initializer && ts.isTaggedTemplateExpression(target.initializer)) return;
  scope.owner.refs.push(["import", reference(node, scope.checker)]);
}
