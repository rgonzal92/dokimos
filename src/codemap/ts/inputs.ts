import ts from "typescript";
import type { FrameRoute } from "../../core/config.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { expression } from "./effects.ts";
import {
  declaration,
  issue,
  line,
  type Opening,
  opening,
  properties,
  reference,
  type Scope,
  unwrap,
} from "./syntax.ts";

type Input = CodeSymbol["inputs"][number];
function input(field: string, binding: string, node: ts.Node): Input {
  return {
    field,
    binding,
    line: line(node),
    target: "",
    prop: "",
    parent: "",
    state: "",
    producer: "",
    call_line: 0,
    uncertain: false,
  };
}
function overridden(node: Opening, key: string) {
  const props = node.attributes.properties;
  return (
    props.some(ts.isJsxSpreadAttribute) ||
    props.filter((a) => ts.isJsxAttribute(a) && a.name.getText() === key).length !== 1
  );
}
function constant(target: ts.VariableDeclaration) {
  return ts.isVariableDeclarationList(target.parent) && !!(target.parent.flags & ts.NodeFlags.Const);
}

function propOf(value: ts.Node, scope: Scope, depth = 0): string | undefined {
  if (depth >= 6) return;
  const item = unwrap(value);
  const source = ts.isPropertyAccessExpression(item) ? item.expression : item;
  const target = declaration(source, scope.checker);
  if (!target || scope.changed.has(target) || scope.changed.has(declaration(item, scope.checker) ?? target))
    return;
  if (
    ts.isVariableDeclaration(target) &&
    target.initializer &&
    constant(target) &&
    !ts.isPropertyAccessExpression(item)
  )
    return propOf(target.initializer, scope, depth + 1);
  if (ts.isParameter(target) && ts.isPropertyAccessExpression(item)) return item.name.text;
  if (ts.isBindingElement(target) && ts.isParameter(target.parent.parent) && !target.dotDotDotToken)
    return (target.propertyName ?? target.name).getText();
}
export function uses(node: ts.Node, scope: Scope) {
  if (scope.owner.kind !== "component") return;
  if (ts.isJsxExpression(node) && node.expression) {
    const field = propOf(node.expression, scope);
    if (!field) return;
    const local = expression(node.expression);
    const attr = node.parent;
    if (ts.isJsxElement(attr)) scope.owner.inputs.push(input(field, `displays ${local}`, node));
    else if (ts.isJsxAttribute(attr) && opening(attr.parent.parent)) {
      const tag = attr.parent.parent;
      const prop = attr.name.getText();
      if (!overridden(tag, prop))
        scope.owner.inputs.push({
          ...input(field, local, node),
          target: reference(tag.tagName, scope.checker),
          prop,
        });
    }
  } else if (ts.isCallExpression(node) && ts.isIdentifier(node.expression)) {
    const args = node.arguments.slice(0, 6);
    for (const arg of args) {
      const field = propOf(arg, scope);
      if (field)
        scope.owner.inputs.push(
          input(field, `${node.expression.text}(${args.map((a) => expression(a)).join(", ")})`, arg),
        );
    }
  }
}
function resolveCall(node: ts.Node, checker: ts.TypeChecker) {
  if (!ts.isCallExpression(node) || !ts.isIdentifier(node.expression)) return;
  const fn = declaration(node.expression, checker);
  if (fn && (ts.isFunctionDeclaration(fn) || ts.isVariableDeclaration(fn))) return node;
}
function producer(value: ts.Node, checker: ts.TypeChecker) {
  let decl = declaration(value, checker);
  if (decl && ts.isShorthandPropertyAssignment(decl))
    decl = checker.getShorthandAssignmentValueSymbol(decl)?.valueDeclaration;
  if (!decl || !ts.isVariableDeclaration(decl) || !decl.initializer || !constant(decl)) return;
  return resolveCall(decl.initializer, checker);
}
function initial(value: ts.PropertyAccessExpression, checker: ts.TypeChecker) {
  const binding = declaration(value.expression, checker);
  if (
    !binding ||
    !ts.isBindingElement(binding) ||
    !ts.isArrayBindingPattern(binding.parent) ||
    binding.parent.elements[0] !== binding
  )
    return;
  const state = binding.parent.parent;
  if (
    !ts.isVariableDeclaration(state) ||
    !constant(state) ||
    !state.initializer ||
    !ts.isCallExpression(state.initializer)
  )
    return;
  const hook = state.initializer;
  const init = hook.arguments[0];
  if (!init || !/^((React\.)?useState)$/.test(hook.expression.getText())) return;
  const body = ts.isArrowFunction(init) ? init.body : init;
  const results = ts.isBlock(body)
    ? body.statements
        .filter(ts.isReturnStatement)
        .flatMap((s) => (s.expression ? [unwrap(s.expression)] : []))
    : [unwrap(body)];
  const calls = [];
  for (const result of results) {
    if (!ts.isObjectLiteralExpression(result) || result.properties.some(ts.isSpreadAssignment)) continue;
    const data = properties(result).get(value.name.text);
    if (data) calls.push(producer(data, checker));
  }
  return calls.length === 1 ? calls[0] : undefined;
}
export function routeInputs(node: Opening, scope: Scope, parent: string) {
  const { checker, owner } = scope;
  for (const [prop, value] of properties(node)) {
    if (!ts.isIdentifier(value) && !ts.isPropertyAccessExpression(value)) continue;
    const call = ts.isPropertyAccessExpression(value) ? initial(value, checker) : producer(value, checker);
    if (!call && !ts.isPropertyAccessExpression(value)) continue;
    const source = input(
      ts.isPropertyAccessExpression(value) ? value.name.text : value.getText(),
      value.getText(),
      value,
    );
    if (ts.isPropertyAccessExpression(value)) source.state = value.expression.getText();
    source.parent = parent;
    source.target = reference(node.tagName, checker);
    source.prop = prop;
    source.uncertain = overridden(node, prop);
    if (call) {
      source.producer = reference(call.expression, checker);
      source.call_line = line(call);
    }
    owner.inputs.push(source);
  }
}
function pathRef(path: string, ref: string) {
  return ref.includes("#") ? ref : `${path}#${ref}`;
}
type Catalog = Map<string, CodeSymbol | null>;
function consumed(page: CodeSymbol, current: Input, files: Catalog, path: string) {
  let queue = [{ path, current }];
  for (let depth = 0; depth < 6; depth++) {
    const next: typeof queue = [];
    for (const step of queue) {
      const ref = pathRef(step.path, step.current.target);
      const item = files.get(ref);
      if (!item || item.ambiguous) continue;
      for (const usage of item.inputs) {
        if (usage.field !== step.current.prop || usage.uncertain) continue;
        if (!usage.target) return true;
        if (next.length >= 128) {
          issue(page, "limit: parent inputs exceed 128");
          return false;
        }
        next.push({ path: ref.split("#")[0] ?? step.path, current: usage });
      }
    }
    if (!next.length) return false;
    queue = next;
  }
  issue(page, "limit: parent input past 6 components");
  return false;
}

function index(files: ReadonlyMap<string, CodeSymbol[]>) {
  const catalog: Catalog = new Map();
  for (const [path, items] of files) {
    for (const item of items) {
      if (!["component", "function", "symbol", "store"].includes(item.kind)) continue;
      const key = pathRef(path, item.name);
      catalog.set(key, catalog.has(key) ? null : item);
    }
  }
  return catalog;
}
function frameProducers(page: CodeSymbol, frameRoutes: readonly FrameRoute[]) {
  const matched = frameRoutes.filter((fr) => fr.paths.includes(page.name));
  if (!matched.length) return;
  for (const source of [...page.inputs]) {
    if (!source.state) continue;
    for (const fr of matched) {
      const producer = fr.producers[source.field];
      if (!producer) continue;
      page.inputs.push({
        ...source,
        producer,
        binding: `postMessage ${source.binding}`,
      });
    }
  }
}
export function bindInputs(
  files: ReadonlyMap<string, CodeSymbol[]>,
  frameRoutes: readonly FrameRoute[] = [],
) {
  const catalog = index(files);
  for (const [path, items] of files) {
    for (const page of items) {
      if (page.kind !== "route") continue;
      frameProducers(page, frameRoutes);
      for (const source of page.inputs) {
        if (!source.producer) continue;
        if (source.uncertain || !consumed(page, source, catalog, path)) {
          source.uncertain = true;
          issue(page, "unresolved input");
        } else if (!page.refs.some(([kind, name]) => kind === "reader" && name === source.producer))
          page.refs.push(["reader", source.producer]);
      }
    }
  }
}

export function writes(root: ts.SourceFile, checker: ts.TypeChecker) {
  const changed = new Set<ts.Declaration>();
  function scan(node: ts.Node) {
    if (
      ts.isBinaryExpression(node) &&
      node.operatorToken.kind >= ts.SyntaxKind.FirstAssignment &&
      node.operatorToken.kind <= ts.SyntaxKind.LastAssignment
    ) {
      const target = declaration(node.left, checker);
      if (target) changed.add(target);
    }
    ts.forEachChild(node, scan);
  }
  scan(root);
  return changed;
}
