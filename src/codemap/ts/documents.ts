import {
  type DefinitionNode,
  Kind,
  parse,
  print,
  type SelectionSetNode,
  type TypeNode,
  visit,
} from "graphql";
import ts from "typescript";
import { fieldContract } from "../../core/endpoints.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { relative } from "./compiler.ts";
import { declaration, issue, line, reference, type Scope, symbol, unwrap } from "./syntax.ts";

const nameOf = (node: TypeNode) => print(node).replace(/[[\]!]/g, "");
type Roots = ReadonlyMap<string, string>;
const defaults: Roots = new Map(["query", "mutation", "subscription"].map((op) => [upper(op), op]));
function upper(text: string) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
function roots(nodes: readonly DefinitionNode[]) {
  const found = nodes.flatMap((node) =>
    node.kind === Kind.SCHEMA_DEFINITION || node.kind === Kind.SCHEMA_EXTENSION
      ? (node.operationTypes ?? []).map((item) => [item.type.name.value, item.operation] as const)
      : [],
  );
  return found.length ? new Map<string, string>(found) : defaults;
}
function selected(set: SelectionSetNode): string[] {
  return set.selections.flatMap((item) => {
    if (item.kind === Kind.INLINE_FRAGMENT) return selected(item.selectionSet);
    return item.kind === Kind.FIELD && item.name.value !== "__typename" ? [item.name.value] : [];
  });
}
function rootFields(node: DefinitionNode, types: Roots, offset: number) {
  if (node.kind !== Kind.OBJECT_TYPE_DEFINITION && node.kind !== Kind.OBJECT_TYPE_EXTENSION) return [];
  const category = types.get(node.name.value);
  if (!category) return [];
  return (node.fields ?? []).map((field) => {
    const at = offset + (field.loc?.startToken.line ?? 1);
    const item = symbol("contract", fieldContract(category, field.name.value), at);
    Object.assign(item, { category, owner: "graphql", aliases: [field.name.value] });
    for (const arg of field.arguments ?? []) {
      const type = nameOf(arg.type);
      const required = arg.type.kind === Kind.NON_NULL_TYPE && !arg.defaultValue;
      item.rules.push([arg.name.value, required ? "required" : "optional", type]);
      item.refs.push(["enum", type], ["input", type]);
    }
    return item;
  });
}
function definition(node: DefinitionNode, offset: number) {
  const at = offset + (node.loc?.startToken.line ?? 1);
  if (node.kind === Kind.OPERATION_DEFINITION || node.kind === Kind.FRAGMENT_DEFINITION) {
    const op = node.kind === Kind.OPERATION_DEFINITION;
    const item = symbol(op ? "operation" : "fragment", node.name?.value ?? `anonymous_${at}`, at);
    visit(node, {
      FragmentSpread(spread) {
        item.spreads.push(spread.name.value);
      },
    });
    if (op) {
      item.category = node.operation;
      item.aliases.push(`${item.name}Document`);
      for (const field of selected(node.selectionSet)) item.refs.push(["resolver", field]);
      for (const variable of node.variableDefinitions ?? []) item.refs.push(["input", nameOf(variable.type)]);
    }
    const root = !op && defaults.get(node.typeCondition.name.value);
    if (root) {
      item.category = root;
      for (const field of selected(node.selectionSet)) item.refs.push(["resolver", field]);
    }
    for (const name of item.spreads) item.refs.push(["fragment", name]);
    return item;
  }
  return schema(node, at);
}
function schema(node: DefinitionNode, at: number) {
  if (node.kind === Kind.INPUT_OBJECT_TYPE_DEFINITION) {
    const item = symbol("input", node.name.value, at);
    for (const field of node.fields ?? []) {
      const target = nameOf(field.type);
      item.rules.push([
        field.name.value,
        field.type.kind === Kind.NON_NULL_TYPE ? "required" : "optional",
        target,
      ]);
      item.refs.push(["enum", target], ["input", target]);
    }
    item.refs.push(["validator", item.name]);
    return item;
  }
  if (node.kind === Kind.ENUM_TYPE_DEFINITION) {
    const item = symbol("enum", node.name.value, at);
    item.rules.push([item.name, "enum", node.values?.map((v) => v.name.value).join("|") ?? ""]);
    return item;
  }
}
export function documents(text: string, offset = 0, inline = false): CodeSymbol[] {
  try {
    const items: CodeSymbol[] = [];
    const { definitions } = parse(text, { maxTokens: 100000 });
    const types = roots(definitions);
    for (const node of definitions) {
      items.push(...rootFields(node, types, offset));
      const item = definition(node, offset);
      if (item) items.push(item);
    }
    if (inline && !items.some((i) => i.kind === "operation" && !i.name.startsWith("anonymous_"))) return [];
    return items;
  } catch {
    if (inline) return [];
    const error = symbol("unresolved", "GraphQL", offset + 1);
    error.reason = "GraphQL parse failure";
    return [error];
  }
}

function template(node: ts.Node, checker: ts.TypeChecker) {
  const tagged = ts.isTaggedTemplateExpression(node) && /^(?:gql|graphql)$/.test(node.tag.getText());
  const wrapped = ts.isCallExpression(node) && /^(?:gql|graphql)$/.test(node.expression.getText());
  const value = tagged ? node.template : wrapped ? node.arguments[0] : node;
  if (!value) return [];
  const inline = !tagged && !wrapped;
  const fragments: string[] = [];
  let text = "";
  if (ts.isStringLiteralLike(value)) text = value.text;
  else if (!inline && ts.isTemplateExpression(value)) {
    text = value.head.text;
    for (const part of value.templateSpans) {
      fragments.push(ts.isIdentifier(part.expression) ? reference(part.expression, checker) : "?");
      text += part.expression.getText().replace(/[^\n]/g, " ") + part.literal.text;
    }
  }
  if (!text || (inline && (!text.includes("{") || !/\b(?:query|mutation|subscription)\b/.test(text))))
    return [];
  const results = documents(text, line(value) - 1, inline);
  return annotate(results, node, value, fragments);
}
function annotate(results: CodeSymbol[], node: ts.Node, value: ts.Node, fragments: string[]) {
  for (const item of results) {
    item.owner = String(line(value));
    item.fragments = fragments;
    if (fragments.includes("?")) issue(item, "unsupported fragment interpolation");
    if (ts.isVariableDeclaration(node.parent)) item.aliases.push(node.parent.name.getText());
  }
  return results;
}

export function documentNode(node: ts.Node, scope: Scope) {
  const found = template(node, scope.checker);
  if (!found.length) return false;
  scope.results.push(...found);
  if (!ts.isVariableDeclaration(node.parent)) {
    for (const op of found) if (op.kind === "operation") scope.owner.refs.push(["operation", op.name]);
  }
  return true;
}
export function client(node: ts.CallExpression, scope: Scope) {
  const { owner, checker } = scope;
  const called = node.expression.getText();
  const hook = /(?:^|\.)use([A-Z]\w*?)?(?:LazyQuery|SuspenseQuery|Query|Mutation|Subscription)$/.exec(called);
  if (!hook) return;
  if (hook[1]) {
    if (!checker.getSymbolAtLocation(node.expression)) owner.refs.push(["operation", hook[1]]);
    return;
  }
  const arg = node.arguments[0] && unwrap(node.arguments[0]);
  if (!arg || ts.isObjectLiteralExpression(arg) || ts.isFunctionLike(arg)) return;
  owner.clients.push([line(node), called]);
  if (ts.isStringLiteralLike(arg) || ts.isTaggedTemplateExpression(arg)) return;
  if (!ts.isIdentifier(arg) && !ts.isPropertyAccessExpression(arg))
    return issue(owner, "computed operation document");
  const target = declaration(arg, checker);
  if (target && ts.isVariableDeclaration(target) && target.initializer) {
    const doc = template(unwrap(target.initializer), checker).filter((x) => x.kind === "operation");
    const prefix =
      target.getSourceFile() === node.getSourceFile() ? "" : `${relative(target.getSourceFile().fileName)}#`;
    if (doc.length === 1 && doc[0]) {
      owner.refs.push(["operation", prefix + doc[0].name]);
      return;
    }
  }
  owner.refs.push(["operation", reference(arg, checker)]);
}
