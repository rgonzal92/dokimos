import ts from "typescript";
import { evidenceText, specText } from "../core/sanitize.ts";
import type { Spec } from "../store/codemap/types.ts";
import { fixtures } from "./_fixtures.ts";
import { navigation } from "./_visits.ts";

function callback(call: ts.CallExpression) {
  const func = call.arguments.find((n) => ts.isArrowFunction(n) || ts.isFunctionExpression(n));
  return func && (ts.isArrowFunction(func) || ts.isFunctionExpression(func)) ? func.body : undefined;
}
const conditional = new Set([
  ts.SyntaxKind.IfStatement,
  ts.SyntaxKind.ForStatement,
  ts.SyntaxKind.ForOfStatement,
  ts.SyntaxKind.ForInStatement,
  ts.SyntaxKind.WhileStatement,
  ts.SyntaxKind.DoStatement,
  ts.SyntaxKind.SwitchStatement,
  ts.SyntaxKind.TryStatement,
  ts.SyntaxKind.ConditionalExpression,
]);
function guarded(node: ts.Node) {
  if (conditional.has(node.kind) || ts.isBindingElement(node) || ts.isOptionalChain(node)) return true;
  if (ts.isBinaryExpression(node))
    return [
      ts.SyntaxKind.AmpersandAmpersandToken,
      ts.SyntaxKind.BarBarToken,
      ts.SyntaxKind.QuestionQuestionToken,
      ts.SyntaxKind.QuestionQuestionEqualsToken,
      ts.SyntaxKind.BarBarEqualsToken,
      ts.SyntaxKind.AmpersandAmpersandEqualsToken,
    ].includes(node.operatorToken.kind);
  return ts.isCallExpression(node) && !!node.questionDotToken;
}

function mayExit(node: ts.Node): boolean {
  if (ts.isFunctionLike(node)) return false;
  if (ts.isReturnStatement(node) || ts.isThrowStatement(node)) return true;
  return !!ts.forEachChild(node, mayExit);
}
function disabled(call: ts.CallExpression) {
  return (
    /^test\.(?:skip|fixme|fail)$/.test(call.expression.getText()) &&
    call.arguments[0]?.kind !== ts.SyntaxKind.FalseKeyword
  );
}
function skipped(node: ts.Node): boolean {
  if (ts.isFunctionLike(node)) return false;
  if (ts.isCallExpression(node) && disabled(node) && !callback(node)) return true;
  if (ts.isIfStatement(node) && node.expression.kind === ts.SyntaxKind.FalseKeyword) return false;
  return !!ts.forEachChild(node, skipped);
}
function endsStep(call: ts.CallExpression, body: ts.Node) {
  const decl = body.parent;
  if (!ts.isArrowFunction(decl) && !ts.isFunctionExpression(decl)) return false;
  const param = decl.parameters[0]?.name;
  if (!param || !ts.isIdentifier(param) || !ts.isPropertyAccessExpression(call.expression)) return false;
  return (
    call.expression.name.text === "skip" &&
    call.expression.expression.getText().replace(/[()!]/g, "") === param.text &&
    call.arguments[0]?.kind !== ts.SyntaxKind.FalseKeyword
  );
}
function interruptsStep(node: ts.Node): boolean {
  if (ts.isFunctionLike(node)) return false;
  if (ts.isThrowStatement(node)) return true;
  if (ts.isTryStatement(node) && node.catchClause)
    return interruptsStep(node.catchClause) || (!!node.finallyBlock && interruptsStep(node.finallyBlock));
  if (
    ts.isCallExpression(node) &&
    node.expression.getText() === "test.step" &&
    ts.isAwaitExpression(node.parent)
  ) {
    const body = callback(node);
    return !!body && interruptsStep(body);
  }
  return !!ts.forEachChild(node, interruptsStep);
}
function stepCalls(node: ts.CallExpression): { calls: ts.CallExpression[]; exit: boolean; skip: boolean } {
  const block = callback(node);
  if (!block) return { calls: [], exit: false, skip: false };
  return {
    calls: unconditional(block),
    exit: ts.isAwaitExpression(node.parent) && interruptsStep(block),
    skip: skipped(block),
  };
}
function unconditional(body: ts.Node) {
  const calls: ts.CallExpression[] = [];
  let ended = false,
    skip = false;
  function visit(node: ts.Node) {
    if (ended || skip || ts.isFunctionLike(node)) return;
    if (guarded(node)) {
      if (ts.isBinaryExpression(node)) visit(node.left);
      ended = ended || mayExit(node);
      skip = skipped(node);
      return;
    }
    if (ts.isCallExpression(node)) {
      if (disabled(node)) skip = true;
      if (endsStep(node, body)) {
        ended = true;
        return;
      }
      if (node.expression.getText() === "test.step") {
        const step = stepCalls(node);
        calls.push(...step.calls);
        ended = step.exit;
        skip = step.skip;
        return;
      }
      calls.push(node);
    }
    ts.forEachChild(node, visit);
    if (ts.isReturnStatement(node) || ts.isThrowStatement(node)) ended = true;
  }
  visit(body);
  return skip ? [] : calls;
}
function matcher(call: ts.CallExpression) {
  if (!ts.isPropertyAccessExpression(call.expression)) return;
  const name = call.expression.name.text;
  if (!/^to[A-Z]/.test(name)) return;
  let expr = call.expression.expression;
  while (ts.isPropertyAccessExpression(expr)) expr = expr.expression;
  if (!ts.isCallExpression(expr) || !/^expect(?:\.soft)?$/.test(expr.expression.getText())) return;
  const raw = ts
    .createPrinter({ removeComments: true })
    .printNode(ts.EmitHint.Expression, call, call.getSourceFile());
  const value = specText(
    raw
      .replace(/\s+/g, " ")
      .replace(/\(\s+/g, "(")
      .replace(/,?\s*\)/g, ")")
      .replaceAll("\\/", "/"),
  );
  if (value === "[withheld]" || /password|secret|token|\/home\//i.test(value)) return `[withheld] ${name}`;
  const safe = evidenceText(value);
  return safe.length > 120 ? `${safe.slice(0, 119)}…` : safe;
}

type Source = { repo: string; path: string; checker: ts.TypeChecker };
function existingTest(source: Source, test: ts.CallExpression, setup: ts.CallExpression[]) {
  const title = test.arguments[0],
    body = callback(test);
  if (!body || !title || !ts.isStringLiteralLike(title)) return;
  const cases = unconditional(body);
  if (!cases.length) return;
  const { repo, path, checker } = source;
  const line = test.getSourceFile().getLineAndCharacterOfPosition(test.getStart()).line + 1;
  const found = cases.map((call) => ({
    name: matcher(call),
    line: call.getSourceFile().getLineAndCharacterOfPosition(call.getStart()).line + 1,
  }));
  const assertions = [...new Set(found.flatMap((c) => c.name ?? []))].slice(0, 8);
  const lines = assertions.map((a) => found.find((c) => c.name === a)?.line ?? 0);
  const result: Spec = {
    repo,
    path,
    line,
    title: specText(title.text),
    assertions,
    lines,
    visits: [],
    controls: [],
    clicks: [],
    apis: [],
  };
  const given = body.parent && ts.isFunctionLike(body.parent) ? body.parent : undefined;
  const extra = given && fixtures(test.expression, given, checker, unconditional);
  navigation(result, [...(extra?.calls ?? []), ...setup, ...cases], checker, unconditional, extra?.classes);
  return result;
}

function suite(source: Source, node: ts.Node, before: ts.CallExpression[], results: Spec[]) {
  if (skipped(node)) return;
  const setup = [...before];
  const list: ts.CallExpression[] = [];
  function collect(child: ts.Node) {
    if (ts.isCallExpression(child)) list.push(child);
    else if (!ts.isFunctionLike(child) && !guarded(child)) ts.forEachChild(child, collect);
  }
  collect(node);
  for (const call of list) {
    const name = call.expression.getText(),
      body = callback(call);
    if (name === "test.beforeEach" && body) setup.push(...unconditional(body));
    if (!body && disabled(call)) return;
  }
  for (const call of list) {
    const name = call.expression.getText();
    if (/^test\.describe(?:\.(?:only|parallel|serial))?$/.test(name)) {
      const body = callback(call);
      if (body) suite(source, body, setup, results);
    } else if (name === "test" || name === "test.only") {
      const result = existingTest(source, call, setup);
      if (result) results.push(result);
    }
  }
}
export function discover(program: ts.Program, path: string, repo: string) {
  const file = program.getSourceFile(path);
  const results: Spec[] = [];
  if (file) suite({ checker: program.getTypeChecker(), path, repo }, file, [], results);
  return results;
}
