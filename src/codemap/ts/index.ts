import ts from "typescript";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { binding, commonOwner } from "./bindings.ts";
import { compiler, type Files } from "./compiler.ts";
import { controls } from "./controls.ts";
import { client, documentNode, documents } from "./documents.ts";
import { behavior, call, conditional, render } from "./effects.ts";
import { fields } from "./fields.ts";
import { frames } from "./frames.ts";
import { uses, writes } from "./inputs.ts";
import { route } from "./routes.ts";
import { issue, ownerOf, type Scope, symbol } from "./syntax.ts";
import { offered, validation } from "./validation.ts";
import { zod, zodOwner } from "./zod.ts";

function nested(node: ts.Node, scope: Scope) {
  const parent = node.parent;
  if (!parent) return scope;
  if (ts.isCaseClause(parent) && parent.expression !== node) return conditional(scope, parent);
  if (ts.isIfStatement(parent) && parent.expression !== node)
    return conditional(scope, parent.expression, parent.elseStatement === node);
  if (ts.isConditionalExpression(parent) && parent.condition !== node)
    return conditional(scope, parent.condition, parent.whenFalse === node);
  if (
    ts.isBinaryExpression(parent) &&
    parent.right === node &&
    ["&&", "||"].includes(parent.operatorToken.getText())
  )
    return conditional(scope, parent.left, parent.operatorToken.getText() === "||");
  return scope;
}
function extractFile(
  source: ts.SourceFile,
  checker: ts.TypeChecker,
  files: Files,
  missing: Map<string, string>,
  resolve: (node: ts.StringLiteralLike) => string | undefined,
) {
  const results: CodeSymbol[] = [];
  const module = symbol("module", "module", 1);
  const ui = controls();
  const sites = new Set<ts.Node>();
  function within(node: ts.Node, parent: Scope) {
    const owner = zodOwner(node, parent) ?? ownerOf(node) ?? commonOwner(node);
    let scope = nested(node, parent);
    if (owner) {
      if (parent.owner !== module && owner.kind === "function") parent.owner.refs.push(["inner", owner.name]);
      results.push(owner);
      scope = { ...parent, owner, guards: [], when: "", hidden: "", binding: "" };
      validation(node, scope);
    } else if (ts.isVariableDeclaration(node)) scope = { ...scope, binding: node.name.getText() };

    return scope;
  }
  function walk(node: ts.Node, parent: Scope, depth: number) {
    if (depth > 200) {
      issue(parent.owner, "limit: blocks nested past 200");
      return;
    }
    if (ts.isImportDeclaration(node) || ts.isTypeNode(node)) return;
    if (documentNode(node, parent)) return;
    let scope = within(node, parent);
    const page = route(node, scope);
    if (page) {
      results.push(page);
      ts.forEachChild(node, (child) => {
        if (ts.isPropertyAssignment(child) && child.name.getText() === "children")
          walk(child, scope, depth + 1);
      });
      return;
    }
    if (ts.isCallExpression(node)) {
      call(node, scope);
      client(node, scope);
    }
    behavior(node, scope);
    binding(node, scope);
    uses(node, scope);
    fields(node, scope.owner);
    if (zod(node, scope)) return;
    offered(node, scope.owner);
    render(node, scope);
    ui.collect(node, scope);
    if (ts.isBlock(node)) {
      for (const step of node.statements) {
        walk(step, scope, depth + 1);
        if (ts.isIfStatement(step) && exits(step.thenStatement))
          scope = conditional(scope, step.expression, true);
      }
      return;
    }
    ts.forEachChild(node, (child) => walk(child, scope, depth + 1));
  }
  walk(
    source,
    {
      owner: module,
      sites,
      guards: [],
      missing,
      checker,
      changed: writes(source, checker),
      facts: new Set(),
      results,
      when: "",
      hidden: "",
      binding: "",
    },
    0,
  );
  ui.finish();
  for (const node of sites) {
    const site = symbol("guard_site", node.getText(), node);
    issue(site, "Note: guard with no effect found");
    results.push(site);
  }
  const sideEffect = missing.get("");
  if (sideEffect) issue(module, sideEffect);
  frames({ source, checker, files, resolve }, results);
  if (module.issues.length || module.refs.length || module.effects.length || module.rules.length)
    results.push(module);
  return results;
}
export function project(root: string, files: Files) {
  const { program, dependencies, resolve, missing, error } = compiler(root, files);
  function extract(path: string): CodeSymbol[] {
    if (/\.(?:gql|graphql)$/.test(path)) return documents(files.get(path) ?? "");
    const source = program.getSourceFile(path);
    if (!source) return [];
    const results = extractFile(source, program.getTypeChecker(), files, missing(source), resolve);
    const reason = error(source);
    if (reason) for (const item of results) issue(item, reason);
    return results;
  }
  return { dependencies, extract, program };
}
function exits(step: ts.Statement) {
  const last = ts.isBlock(step) ? step.statements.at(-1) : step;
  return last && (ts.isReturnStatement(last) || ts.isThrowStatement(last));
}

export { bindInputs } from "./inputs.ts";
