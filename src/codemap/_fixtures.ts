import ts from "typescript";
import { declared } from "./_values.ts";

type Classes = Map<string, ts.ClassLikeDeclaration>;
export type Fixtures = { calls: ts.CallExpression[]; classes: Classes };
type Read = (body: ts.Node) => ts.CallExpression[];

function extensions(node: ts.Expression, checker: ts.TypeChecker) {
  const found: ts.ObjectLiteralExpression[] = [];
  let current: ts.Node | undefined = node;
  for (let depth = 0; current && depth < 6; depth++) {
    if (ts.isIdentifier(current)) {
      const decl: ts.Declaration | undefined = declared(current, checker);
      current = decl && ts.isVariableDeclaration(decl) ? decl.initializer : undefined;
    }
    if (!current || !ts.isCallExpression(current) || !ts.isPropertyAccessExpression(current.expression))
      break;
    const [options] = current.arguments;
    if (current.expression.name.text === "extend" && options && ts.isObjectLiteralExpression(options))
      found.push(options);
    current = current.expression.expression;
  }
  return found;
}

function definition(name: string, sources: ts.ObjectLiteralExpression[]) {
  for (const source of sources)
    for (const item of source.properties) {
      if (item.name?.getText() !== name) continue;
      if (ts.isMethodDeclaration(item)) return item;
      if (!ts.isPropertyAssignment(item)) return;
      const value = ts.isArrayLiteralExpression(item.initializer)
        ? item.initializer.elements[0]
        : item.initializer;
      return value && (ts.isArrowFunction(value) || ts.isFunctionExpression(value)) ? value : undefined;
    }
}

function supplied(body: ts.Node, checker: ts.TypeChecker, use: string) {
  let found: ts.ClassLikeDeclaration | undefined;
  function visit(node: ts.Node) {
    if (ts.isCallExpression(node) && node.expression.getText() === use) {
      let value: ts.Node | undefined = node.arguments[0];
      const decl = value && ts.isIdentifier(value) ? declared(value, checker) : undefined;
      if (decl && ts.isVariableDeclaration(decl)) value = decl.initializer;
      const target = value && ts.isNewExpression(value) ? declared(value.expression, checker) : undefined;
      if (target && ts.isClassLike(target)) found = target;
    }
    ts.forEachChild(node, visit);
  }
  visit(body);
  return found;
}

function requested(fn: ts.SignatureDeclaration) {
  const pattern = fn.parameters[0]?.name;
  if (!pattern || !ts.isObjectBindingPattern(pattern)) return [];
  return pattern.elements.map(
    (item) => [(item.propertyName ?? item.name).getText(), item.name.getText()] as const,
  );
}

export function fixtures(
  test: ts.Expression,
  fn: ts.SignatureDeclaration,
  checker: ts.TypeChecker,
  read: Read,
): Fixtures {
  const sources = extensions(test, checker);
  const result: Fixtures = { calls: [], classes: new Map() };
  const seen = new Set<string>();
  function add(target: ts.SignatureDeclaration, depth: number) {
    for (const [name, local] of requested(target)) {
      const source = definition(name, sources);
      if (!source?.body || depth > 4) continue;
      const found = supplied(source.body, checker, source.parameters[1]?.name.getText() ?? "use");
      if (found) result.classes.set(local, found);
      if (seen.has(name)) continue;
      seen.add(name);
      add(source, depth + 1);
      result.calls.push(...read(source.body));
    }
  }
  if (sources.length) add(fn, 0);
  return result;
}
