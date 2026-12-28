import ts from "typescript";
import { choice, readable } from "../../core/rules.ts";
import { isPrivate, shown } from "../../core/sanitize.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { parse } from "../_parser.ts";
import { declaration, issue, properties, reference, type Scope, string, symbol, unwrap } from "./syntax.ts";

function imported(node: ts.Node, scope: Scope) {
  if (!ts.isIdentifier(node)) return;
  const decl = scope.checker.getSymbolAtLocation(node)?.declarations?.[0];
  if (!decl) return { name: node.text, from: "" };
  if (!ts.isImportSpecifier(decl) && !ts.isImportClause(decl) && !ts.isNamespaceImport(decl)) return;
  if (ts.isImportSpecifier(decl) && decl.isTypeOnly) return;
  const clause = ts.isImportSpecifier(decl)
    ? decl.parent.parent
    : ts.isImportClause(decl)
      ? decl
      : decl.parent;
  if (clause.isTypeOnly) return;
  const name = ts.isImportSpecifier(decl) ? (decl.propertyName ?? decl.name).text : "default";
  return { name, from: string(clause.parent.moduleSpecifier) };
}
function namespace(node: ts.Node, scope: Scope) {
  const lib = imported(node, scope);
  if (!lib?.from) return lib?.name === "z";
  return ["z", "default"].includes(lib.name) && /^zod(?:\/v[34])?$/.test(lib.from);
}
function object(node: ts.Node, scope: Scope) {
  if (!ts.isCallExpression(node) || !ts.isPropertyAccessExpression(node.expression)) return;
  const access = node.expression;
  if (access.name.text === "object" && namespace(access.expression, scope)) return access.expression;
}
function local(node: ts.VariableDeclaration, scope: Scope) {
  const fn = ts.findAncestor(node, ts.isFunctionLike);
  const init = node.initializer && unwrap(node.initializer);
  const lib = init && object(init, scope);
  if (!fn || !lib || !scope.checker.getSymbolAtLocation(lib)) return;
  const owner =
    ts.getNameOfDeclaration(fn) ?? (ts.isVariableDeclaration(fn.parent) ? fn.parent.name : undefined);
  return `${owner?.getText() ?? "anonymous"}.${node.name.getText()}`;
}
export function zodOwner(node: ts.Node, scope: Scope) {
  if (ts.isExportAssignment(node) && object(unwrap(node.expression), scope)) {
    const item = symbol("symbol", "default", node);
    item.exported = true;
    return item;
  }
  if (!ts.isVariableDeclaration(node) || !ts.isIdentifier(node.name) || !node.initializer) return;
  const z = object(unwrap(node.initializer), scope);
  if (!z) return;
  if (scope.owner.kind !== "module" && !scope.checker.getSymbolAtLocation(z)) return;
  return symbol("symbol", local(node, scope) ?? node.name.text, node);
}

const limits = new Map(
  Object.entries({
    min: "min",
    max: "max",
    length: "length",
    gt: "GreaterThan",
    gte: "min",
    lt: "LessThan",
    lte: "max",
  }),
);
const flags = new Set([
  "required",
  "email",
  "int",
  "positive",
  "nonnegative",
  "url",
  "uuid",
  "nullable",
  "optional",
]);
function literal(node: ts.Node) {
  if (ts.isStringLiteralLike(node)) return choice(node.text);
  const raw = node.getText();
  if (/^-?\d+(?:\.\d+)?$/.test(raw)) return raw;
}
function enumValues(value: ts.Node, scope: Scope) {
  const target = declaration(value, scope.checker);
  if (target && ts.isEnumDeclaration(target)) {
    if (target.members.length > 100) return;
    return target.members.map((m) => choice(scope.checker.getConstantValue(m)));
  }
  if (
    target &&
    ts.isVariableDeclaration(target) &&
    target.initializer &&
    ts.isVariableDeclarationList(target.parent) &&
    target.parent.flags & ts.NodeFlags.Const
  )
    value = unwrap(target.initializer);
  if (value.end - value.pos > 8192) return;
  if (ts.isArrayLiteralExpression(value)) {
    const tree = parse(value.getText(), "TypeScript");
    const list = tree.find({ rule: { kind: "array" } });
    if (!list || tree.find({ rule: { kind: "ERROR" } }) || list.find({ rule: { kind: "spread_element" } }))
      return;
    return value.elements.map(literal);
  }
  if (ts.isObjectLiteralExpression(value))
    return value.properties.map((p) => (ts.isPropertyAssignment(p) ? literal(p.initializer) : undefined));
}
function options(call: ts.CallExpression, scope: Scope) {
  const first = call.arguments[0];
  const values = first && enumValues(unwrap(first), scope);
  if (
    values?.length &&
    values.length <= 100 &&
    values.every((v) => v && !v.includes("|") && readable(v) === v)
  ) {
    const text = [...new Set(values)].join("|");
    if (text.length <= 520) return ["enum", text];
  }
  issue(scope.owner, "Dynamic, oversized or sensitive Zod choices withheld");
}
function refine(call: ts.CallExpression, method: string, scope: Scope) {
  if (method === "enum" || method === "nativeEnum") return options(call, scope);
  if (flags.has(method)) return [method, ""];
  if (method === "nonempty") return ["required", ""];
  const limit = limits.get(method);
  if (!limit && method !== "regex") return;
  const first = call.arguments[0];
  const value = first?.getText() ?? "";
  if (value.length <= 120 && !isPrivate(value)) {
    if (limit && /^-?(?:\d+|\d*\.\d+)(?:[eE][+-]?\d+)?$/.test(value)) return [limit, value];
    if (!limit && first && ts.isRegularExpressionLiteral(first)) return ["regex", value];
  }
  issue(scope.owner, "Dynamic or sensitive Zod bound withheld");
}

function save(scope: Scope, node: ts.Node, method: string, rules: CodeSymbol["rules"]) {
  const { owner, checker } = scope;
  const start = owner.rules.length;
  const shorthand = !checker.getSymbolAtLocation(node);
  for (const r of rules.reverse()) if (!shorthand || r[1] !== "optional") owner.rules.push(r);
  const type = method === "number" || method === "string" ? method : "";
  if (owner.rules.length > start) owner.control_rules.push([start, owner.rules.length, [], type, ""]);
}
function fieldRules(scope: Scope, field: string, node: ts.Node, level: number) {
  const rules: CodeSymbol["rules"] = [];
  const owner = scope.owner;
  let implied = true;
  for (let depth = 0; depth < 32; depth++) {
    if (!ts.isCallExpression(node) || !ts.isPropertyAccessExpression(node.expression)) return;
    const method = node.expression.name.text;
    if (/^(?:array|transform|pipe|or|and|union|preprocess|tuple|intersection|catch)$/.test(method)) {
      issue(owner, "Unsupported Zod transformation or compound rule");
      return;
    }
    if (method === "object" && object(node, scope)) fields(node, scope, `${field}.`, level + 1);
    const [rule, value] = refine(node, method, scope) ?? [];
    if (rule) rules.push([field, rule, value ?? ""]);
    if (/^(optional|default|nullish|catch|required|nonempty)$/.test(method)) implied = false;
    node = unwrap(node.expression.expression);
    if (ts.isPropertyAccessExpression(node) && node.name.text === "coerce") node = node.expression;
    if (!namespace(node, scope)) continue;
    save(scope, node, method, rules);
    if (implied) owner.rules.push([field, "required", ""]);
    return;
  }
  issue(owner, "Zod refinements exceed 32 calls");
}

function fields(call: ts.CallExpression, scope: Scope, prefix = "", level = 0) {
  const shape = call.arguments[0];
  if (
    level > 12 ||
    !shape ||
    !ts.isObjectLiteralExpression(shape) ||
    shape.properties.length > 200 ||
    shape.properties.some(ts.isSpreadAssignment)
  ) {
    issue(scope.owner, "Expected a static Zod object with up to 200 fields");
    return;
  }
  for (const [name, value] of properties(shape)) {
    if (shown(name) !== name) issue(scope.owner, "Dynamic or sensitive Zod field withheld");
    else fieldRules(scope, prefix + name, value, level);
  }
}
function use(value: ts.Node, scope: Scope) {
  if (ts.isCallExpression(value) && object(value, scope)) return fields(value, scope);
  const target = declaration(value, scope.checker);
  if (!target || scope.changed.has(target)) return;
  const init = ts.isExportAssignment(target)
    ? target.expression
    : ts.isVariableDeclaration(target)
      ? target.initializer
      : undefined;
  const name = ts.isVariableDeclaration(target) ? local(target, scope) : undefined;
  if (init && object(unwrap(init), scope))
    scope.owner.refs.push(["call", name ?? reference(value, scope.checker)]);
}
export function zod(node: ts.Node, scope: Scope) {
  if (
    ts.isJsxAttribute(node) &&
    /^(?:validationSchema|schema)$/.test(node.name.getText()) &&
    node.initializer
  )
    return use(unwrap(node.initializer), scope);
  if (!ts.isCallExpression(node)) return;
  if (object(node, scope)) {
    let parent = node.parent;
    while (
      ts.isParenthesizedExpression(parent) ||
      ts.isAsExpression(parent) ||
      ts.isSatisfiesExpression(parent)
    )
      parent = parent.parent;
    if (ts.isVariableDeclaration(parent) || ts.isExportAssignment(parent)) fields(node, scope);
    return true;
  }
  const callee = node.expression;
  if (ts.isPropertyAccessExpression(callee) && /^(safeParse|parse)(Async)?$/.test(callee.name.text))
    return use(unwrap(callee.expression), scope);
  const resolver = imported(callee, scope);
  if (
    resolver?.name === "zodResolver" &&
    (!resolver.from || resolver.from === "@hookform/resolvers/zod") &&
    node.arguments[0]
  )
    use(unwrap(node.arguments[0]), scope);
}
