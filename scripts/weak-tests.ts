import ts from "typescript";

function walk(node: ts.Node, visit: (node: ts.Node) => void) {
  visit(node);
  ts.forEachChild(node, (child) => walk(child, visit));
}

function expects(call: ts.CallExpression) {
  if (!ts.isPropertyAccessExpression(call.expression)) return false;
  const matcher = call.expression.name.text;
  let subject = call.expression.expression;
  while (ts.isPropertyAccessExpression(subject)) subject = subject.expression;
  if (!ts.isCallExpression(subject) || subject.expression.getText() !== "expect") return false;
  const target = subject.arguments[0];
  if (
    !target ||
    ts.isLiteralExpression(target) ||
    [ts.SyntaxKind.TrueKeyword, ts.SyntaxKind.FalseKeyword, ts.SyntaxKind.NullKeyword].includes(target.kind)
  )
    return false;
  if (ts.isIdentifier(target) && target.text === "undefined") return false;
  if (
    /^(?:toHaveBeen|toBeCalled|lastCalledWith|nthCalledWith|toHaveReturned|toHaveLast|toHaveNth)/.test(
      matcher,
    )
  )
    return false;
  if (["toBeDefined", "toBeInstanceOf", "toBeTypeOf"].includes(matcher)) return false;
  const negated = call.expression.expression.getText().endsWith(".not");
  return !(negated && ["toBeNull", "toBeUndefined"].includes(matcher));
}
function behavior(node: ts.Node, helpers: Set<string>) {
  let checked = false;
  walk(node, (child) => {
    if (!ts.isCallExpression(child) || checked) return;
    const name = child.expression.getText();
    if (helpers.has(name) || /^assert(?:\.|$)/.test(name) || name === "fc.assert" || expects(child))
      checked = true;
  });
  return checked;
}

export function weak(file: ts.SourceFile) {
  const helpers = new Set<string>(),
    functions = new Map<string, ts.Node>();
  const tests = new Map<string, ts.Expression>();
  walk(file, (node) => {
    if (ts.isFunctionDeclaration(node) && node.name && node.body) functions.set(node.name.text, node.body);
    if (
      ts.isVariableDeclaration(node) &&
      node.initializer &&
      (ts.isArrowFunction(node.initializer) || ts.isFunctionExpression(node.initializer))
    )
      functions.set(node.name.getText(), node.initializer.body);
    if (!ts.isCallExpression(node)) return;
    const callee = node.expression.getText();
    if (
      !/^(test|it)(?:$|\.(?:only|skip|concurrent|fails|sequential)$|\.(?:each|skipIf|runIf)\()/.test(callee)
    )
      return;
    const [name, maybeBody, last] = node.arguments;
    const body = maybeBody && ts.isObjectLiteralExpression(maybeBody) ? last : maybeBody;
    if (name && body)
      tests.set(`${file.getLineAndCharacterOfPosition(node.getStart()).line + 1} ${name.getText()}`, body);
  });
  for (let size = -1; size !== helpers.size; ) {
    size = helpers.size;
    for (const [name, body] of functions)
      if (!helpers.has(name) && behavior(body, helpers)) helpers.add(name);
  }
  const problems = [];
  for (const [label, body] of tests) {
    if (!helpers.has(body.getText()) && !behavior(body, helpers))
      problems.push(`${file.fileName}:${label} checks no behavior`);
  }
  return problems;
}
