import ts from "typescript";
import * as v from "valibot";
import { codeSymbol } from "../../core/models.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import type { Files } from "./compiler.ts";
import {
  ancestors,
  declaration,
  issue,
  line,
  opening,
  properties,
  reference,
  string,
  symbol,
} from "./syntax.ts";

type Frame = NonNullable<CodeSymbol["frame"]>;
type Context = {
  source: ts.SourceFile;
  checker: ts.TypeChecker;
  files: Files;
  resolve: (node: ts.StringLiteralLike) => string | undefined;
};

function children<T extends ts.Node>(root: ts.Node, predicate: (node: ts.Node) => node is T): T[] {
  const items: T[] = [];
  const queue = [root];
  while (queue.length) {
    const node = queue.pop();
    if (!node) break;
    if (predicate(node)) items.push(node);
    ts.forEachChild(node, (n) => {
      queue.push(n);
    });
  }
  return items.reverse();
}
function compact(node?: ts.Node) {
  return node?.getText().replace(/\s+/g, "") ?? "";
}
function frame(config: string, node: ts.Node): Frame {
  const at = line(node);
  const result = v.parse(codeSymbol, { kind: "frame", line: at, name: "", frame: { config, line: at } });
  if (!result.frame) throw new Error("Missing frame data.");
  return result.frame;
}
function configPath(node: ts.Node | undefined, context: Context) {
  if (!node) return "";
  const decl = context.checker.getSymbolAtLocation(node)?.declarations?.[0];
  if (!decl) return "";
  for (const parent of ancestors(decl)) {
    if (ts.isImportDeclaration(parent) && ts.isStringLiteralLike(parent.moduleSpecifier))
      return context.resolve(parent.moduleSpecifier) ?? "";
  }
  return "";
}
function validateConfig(text: string, owner: CodeSymbol) {
  try {
    const rows: unknown = JSON.parse(text);
    if (!rows || typeof rows !== "object" || Array.isArray(rows)) return [];
    const source = ts.parseJsonText("frames.json", text);
    for (const node of children(source, ts.isObjectLiteralExpression)) {
      if (properties(node).size !== node.properties.length) return [];
    }
    return pathsFor(rows, owner);
  } catch {
    return [];
  }
}
function pathsFor(rows: object, owner: CodeSymbol) {
  const paths: string[] = [],
    origins = new Set<string>();
  for (const row of Object.values(rows)) {
    if (!row || typeof row.origin !== "string" || !Array.isArray(row.paths)) return [];
    if (!/^https?:\/\/[\w.-]+(?::\d{1,5})?$/.test(row.origin) || origins.has(row.origin)) return [];
    origins.add(row.origin);
    for (const path of row.paths) {
      if (typeof path !== "string" || !/^\/[\w:/.-]*$/.test(path)) return [];
      if (paths.length === 128 || path.length > 121) {
        issue(
          owner,
          paths.length === 128
            ? "limit: frame routes exceed 128"
            : "limit: frame path exceeds 120 after slash",
        );
        return [];
      }
      paths.push(path);
    }
  }
  return new Set(paths).size === paths.length ? paths : [];
}
function fields(node?: ts.Node) {
  if (
    !node ||
    !ts.isObjectLiteralExpression(node) ||
    !node.properties.every(ts.isShorthandPropertyAssignment)
  )
    return [];
  return node.properties.map((p) => p.getText()).sort();
}

function matcher(fn: ts.FunctionDeclaration, item: CodeSymbol) {
  const [paths, route] = item.parameters;
  const stmt = fn.body?.statements[0];
  if (fn.body?.statements.length !== 1 || !stmt || !ts.isReturnStatement(stmt)) return;
  const expr = stmt.expression;
  if (!expr || !ts.isCallExpression(expr)) return;
  const arg = expr.arguments[0];
  if (arg && ts.isArrowFunction(arg) && compact(expr.expression) === `${paths}.some`) {
    const param = arg.parameters[0]?.name.getText();
    item.route_matcher = compact(arg.body) === `matchPath(${param},${route})`;
  } else item.route_matcher = compact(expr) === `${paths}.includes(${route})`;
  if (!arg || string(arg) !== "iframe" || expr.expression.getText() !== "createElement") return;
  const props = expr.arguments[1];
  const attrs = item.parameters[3];
  item.frame_factory =
    !!props &&
    ts.isObjectLiteralExpression(props) &&
    properties(props).get("src")?.getText() === "origin" &&
    props.properties.some((p) => ts.isSpreadAssignment(p) && p.expression.getText() === attrs);
}
function environment(ctx: Context, values: ts.CallExpression, results: CodeSymbol[]) {
  const config = configPath(values.arguments[0], ctx);
  const define = children(ctx.source, ts.isCallExpression).find(
    (c) => compact(c.expression) === "defineConfig",
  );
  const arg = define?.arguments[0];
  if (!arg || !ts.isObjectLiteralExpression(arg) || !config) return;
  const options = properties(arg);
  const macros = options.get("define"),
    server = options.get("server");
  if (!macros || !ts.isObjectLiteralExpression(macros) || !server || !ts.isObjectLiteralExpression(server))
    return;
  for (const [env, value] of properties(macros)) {
    if (
      !env.startsWith("import.meta.env.") ||
      !ts.isCallExpression(value) ||
      compact(value.expression) !== "JSON.stringify"
    )
      continue;
    const ref = value.arguments[0] && declaration(value.arguments[0], ctx.checker);
    if (
      !ref ||
      !ts.isVariableDeclaration(ref) ||
      !ref.initializer ||
      !ts.isTemplateExpression(ref.initializer)
    )
      continue;
    const origin = /^`https?:\/\/\$\{(\w+)\.host\}:\$\{\1\.port\}`$/.exec(compact(ref.initializer));
    if (
      !origin ||
      !server.properties.some((p) => ts.isSpreadAssignment(p) && compact(p.expression) === origin[1])
    )
      continue;
    const item = symbol("frame", "origin", arg);
    item.frame = frame(config, arg);
    item.frame.env = env;
    results.push(item);
  }
}
function sentValues(post: ts.CallExpression, ctx: Context, msg: Frame) {
  const body = post.parent.parent;
  if (!ts.isBlock(body) || !ts.isFunctionDeclaration(body.parent) || !body.parent.name) return;
  const fn = body.parent;
  const uses = children(fn.parent, ts.isCallExpression);
  if (!uses.some((c) => declaration(c.expression, ctx.checker) === fn && c.parent.parent === fn.parent))
    return;
  for (const stmt of body.statements) {
    if (
      !ts.isVariableStatement(stmt) ||
      stmt.pos >= post.pos ||
      !(stmt.declarationList.flags & ts.NodeFlags.Const)
    )
      continue;
    for (const d of stmt.declarationList.declarations) {
      if (!d.initializer || !ts.isCallExpression(d.initializer) || d.initializer.arguments.length) continue;
      const ref = reference(d.initializer.expression, ctx.checker);
      if (msg.fields.includes(d.name.getText()) && ref.includes("#"))
        msg.producers[d.name.getText()] = [ref, line(d)];
    }
  }
}
function sender(post: ts.CallExpression, ctx: Context, fn: ts.FunctionDeclaration) {
  const receiver = /^(\w+)\.ref\.current\?\.contentWindow\?\.postMessage$/.exec(compact(post.expression));
  if (!receiver || !fn.body || compact(post.arguments[1]) !== `${receiver[1]}.origin`) return;
  const first = children(post.expression, ts.isIdentifier)[0];
  const decl = first && declaration(first, ctx.checker);
  if (!decl || !ts.isVariableDeclaration(decl) || decl.parent.parent.parent !== fn.body) return;
  const find = decl.initializer;
  if (
    !find ||
    !ts.isCallExpression(find) ||
    !ts.isPropertyAccessExpression(find.expression) ||
    find.expression.name.text !== "find"
  )
    return;
  const all = find.expression.expression;
  const selector = find.arguments[0];
  if (!selector || !ts.isArrowFunction(selector) || !ts.isCallExpression(selector.body)) return;
  const match = selector.body;
  if (compact(match.arguments[0]) !== `${compact(selector.parameters[0]?.name)}.paths`) return;
  const binding = declaration(all, ctx.checker);
  if (!binding || !ts.isBindingElement(binding) || !ts.isArrayBindingPattern(binding.parent)) return;
  const init = binding.parent.parent;
  if (!ts.isVariableDeclaration(init) || !init.initializer || !ts.isCallExpression(init.initializer)) return;
  const entries = children(init.initializer, ts.isCallExpression).find(
    (c) => compact(c.expression) === "Object.entries",
  );
  const config = configPath(entries?.arguments[0], ctx);
  if (!config) return;
  const msg = frame(config, post);
  msg.matcher = reference(match.expression, ctx.checker);
  msg.route = compact(match.arguments[1]);
  msg.fields = fields(post.arguments[0]);
  msg.factory = factory(fn.body, all.getText(), decl.name.getText(), ctx.checker);
  sentValues(post, ctx, msg);
  return msg;
}
function factory(body: ts.Block, all: string, active: string, checker: ts.TypeChecker) {
  const render = body.statements.find(ts.isReturnStatement)?.expression;
  if (!render || !ts.isCallExpression(render) || compact(render.expression) !== `${all}.map`) return "";
  const fn = render.arguments[0];
  if (!fn || !ts.isArrowFunction(fn) || !ts.isCallExpression(fn.body)) return "";
  const [id, row, visible, attrs] = fn.body.arguments;
  const name = compact(fn.parameters[0]?.name);
  if (compact(id) !== `${name}.id` || compact(row) !== name || compact(visible) !== `${active}===${name}`)
    return "";
  if (!attrs || !ts.isObjectLiteralExpression(attrs) || !attrs.properties.every(ts.isPropertyAssignment))
    return "";
  const props = properties(attrs);
  if (
    [...props.keys()].some((k) => !["ref", "className"].includes(k)) ||
    compact(props.get("ref")) !== `${name}.ref`
  )
    return "";
  return reference(fn.body.expression, checker);
}
function receiving(body: ts.Block, config: string, msg: Frame, checker: ts.TypeChecker) {
  const listeners = children(body, ts.isCallExpression).filter(
    (c) => compact(c.expression) === "window.addEventListener" && string(c.arguments[0]) === "message",
  );
  const listener = listeners[0]?.arguments[1];
  const handler = listener && declaration(listener, checker);
  if (
    listeners.length !== 1 ||
    !handler ||
    !ts.isFunctionDeclaration(handler) ||
    !handler.body ||
    handler.parameters.length !== 1
  )
    return;
  const [guard, destructure, ...rest] = handler.body.statements;
  if (!guard || !ts.isIfStatement(guard) || !ts.isReturnStatement(guard.thenStatement)) return;
  const event = handler.parameters[0]?.name.getText();
  const check = /^(\w+)\.origin!==(import\.meta\.env\.\w+)\|\|\1\.source!==window\.parent$/.exec(
    compact(guard.expression),
  );
  if (!check || check[1] !== event || !destructure || !ts.isVariableStatement(destructure)) return;
  msg.env = check[2] ?? "";
  msg.guard = line(guard);
  const data = destructure.declarationList.declarations[0];
  if (!data || !ts.isObjectBindingPattern(data.name) || compact(data.initializer) !== `${event}.data??{}`)
    return;
  if (data.name.elements.some((e) => e.propertyName || e.dotDotDotToken || e.initializer)) return;
  msg.fields = data.name.elements.map((e) => e.name.getText()).sort();
  gateState(rest, config, msg, checker);
}
function gateState(rest: ts.Statement[], config: string, msg: Frame, checker: ts.TypeChecker) {
  const gate = rest.find(ts.isIfStatement);
  if (!gate || !ts.isReturnStatement(gate.thenStatement) || compact(gate.expression).includes("&&")) return;
  const checks = children(gate.expression, ts.isPrefixUnaryExpression)
    .filter((e) => e.operator === ts.SyntaxKind.ExclamationToken)
    .map((e) => e.operand)
    .filter(ts.isCallExpression);
  const matcher = checks.find((c) => compact(c.arguments[0]) === `${config}.paths`);
  if (!matcher) return;
  msg.route = compact(matcher.arguments[1]);
  msg.matcher = reference(matcher.expression, checker);
  msg.checked = checks.filter((c) => c.arguments.length === 1).map((c) => compact(c.arguments[0]));
  for (const update of rest.filter(ts.isExpressionStatement)) {
    if (ts.isCallExpression(update.expression) && update.pos > gate.pos)
      state(update.expression, msg, checker);
  }
}
function state(update: ts.CallExpression, msg: Frame, checker: ts.TypeChecker) {
  const setter = declaration(update.expression, checker);
  if (
    !setter ||
    !ts.isBindingElement(setter) ||
    !ts.isArrayBindingPattern(setter.parent) ||
    setter.parent.elements[1] !== setter
  )
    return;
  const decl = setter.parent.parent;
  if (
    !ts.isVariableDeclaration(decl) ||
    !decl.initializer ||
    !ts.isCallExpression(decl.initializer) ||
    compact(decl.initializer.expression) !== "useState"
  )
    return;
  if (fields(update.arguments[0]).join(",") !== msg.fields.join(",")) return;
  msg.state = compact(setter.parent.elements[0]);
  msg.line = line(update);
}
function receiver(ctx: Context, results: CodeSymbol[], values: ts.CallExpression) {
  const config = configPath(values.arguments[0], ctx);
  const find = values.parent.parent;
  if (!ts.isCallExpression(find) || !ts.isVariableDeclaration(find.parent)) return;
  const name = find.parent.name.getText();
  if (!/\.find\(\w+=>\w+\.origin===location\.origin\)$/.test(compact(find))) return;
  const branch = children(find.parent.parent.parent.parent, ts.isConditionalExpression).find(
    (c) => compact(c.condition) === name,
  );
  if (!branch || !opening(branch.whenTrue)) return;
  const child = branch.whenTrue;
  const decl = declaration(child.tagName, ctx.checker);
  const item = results.find((i) => i.kind === "component" && i.name === child.tagName.getText());
  if (!item || !decl || !ts.isFunctionDeclaration(decl) || !decl.body) return;
  const msg = frame(config, child);
  item.frame = msg;
  const sender = children(branch.whenFalse, opening)[0];
  const key = [...properties(child)].find(([, v]) => compact(v) === name)?.[0];
  if (!key || !sender || !config) return;
  msg.paths = validateConfig(ctx.files.get(config) ?? "", item);
  msg.sender = reference(sender.tagName, ctx.checker);
  receiving(decl.body, key, msg, ctx.checker);
}
export function frames(ctx: Context, results: CodeSymbol[]) {
  for (const fn of ctx.source.statements.filter(ts.isFunctionDeclaration)) {
    const item = results.find((i) => ["function", "component"].includes(i.kind) && i.name === fn.name?.text);
    if (!item || !fn.body) continue;
    matcher(fn, item);
    if (item.kind === "component" && fn.getText().includes("postMessage")) {
      const posts = children(fn.body, ts.isCallExpression).filter((c) =>
        compact(c.expression).endsWith("contentWindow?.postMessage"),
      );
      if (posts.length === 1 && posts[0]) item.frame = sender(posts[0], ctx, fn) ?? null;
    }
  }
  if (!ctx.source.text.includes("Object.values")) return;
  const values = children(ctx.source, ts.isCallExpression).filter(
    (c) => compact(c.expression) === "Object.values",
  );
  for (const value of values) {
    if (ctx.source.fileName.endsWith("/vite.config.ts")) environment(ctx, value, results);
    else receiver(ctx, results, value);
  }
}

type Catalog = ReadonlyMap<string, CodeSymbol | null>;
function compatible(sent: Frame, received: Frame, field: string, catalog: Catalog) {
  if (!received.env || !sent.config || sent.config !== received.config) return false;
  if (!sent.route || sent.route !== received.route || !sent.fields.includes(sent.route)) return false;
  if (sent.fields.join(",") !== received.fields.join(",") || !received.checked.includes(field)) return false;
  if (!sent.matcher || sent.matcher !== received.matcher || !catalog.get(sent.matcher)?.route_matcher)
    return false;
  return catalog.get(sent.factory)?.frame_factory;
}
export function messages(files: ReadonlyMap<string, CodeSymbol[]>, catalog: Catalog) {
  const origins = [...files.values()].flatMap((items) => items.filter((i) => i.kind === "frame"));
  return (path: string, page: CodeSymbol) => {
    for (const source of [...page.inputs]) {
      if (!source.state) continue;
      const receiver = catalog.get(`${path}#${source.parent}`)?.frame;
      if (!receiver) continue;
      const sender = catalog.get(receiver.sender)?.frame;
      const producer = sender?.producers[source.field];
      const env = origins.filter((i) => i.frame?.config === receiver.config && i.frame.env === receiver.env);
      if (
        sender &&
        producer &&
        source.state === receiver.state &&
        receiver.paths.includes(page.name) &&
        env.length === 1 &&
        compatible(sender, receiver, source.field, catalog)
      ) {
        page.inputs.push({
          ...source,
          producer: producer[0],
          call_line: producer[1],
          binding: `postMessage ${source.binding}`,
        });
      } else issue(page, "unresolved frame message");
    }
  };
}
