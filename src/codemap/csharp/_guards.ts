import type { SgNode } from "@ast-grep/napi";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { bound, settled } from "../_limits.ts";
import { enumRefs } from "./_inputs.ts";
import { serviceCalls } from "./_services.ts";
import { type Attributes, attributes, children, compact, symbol } from "./_syntax.ts";

const forks = new Set(["if_statement", "switch_statement", "lambda_expression", "local_function_statement"]);
const refusal =
  /^return\s+(?:(?:Typed)?Results\.)?(?:(?:Forbid|Unauthorized|Challenge|BadRequest|ValidationProblem|Conflict|UnprocessableEntity|Problem|NotFound)\s*\(|StatusCode\s*\(\s*(?:\w+\.)*(?:Status)?[45]\d\d)/;
const permission =
  /^(?:(?:Check|Authorize|Require)\w*(?:Access|Permission|Policy|Role)\w*|Authorize[A-Z]\w*)$/;

function refuses(branch: SgNode | null) {
  const waiting = branch ? [branch] : [];
  while (waiting.length) {
    const node = waiting.pop();
    if (!node) break;
    if (
      node.kind() === "throw_statement" ||
      (node.kind() === "return_statement" && refusal.test(node.text()))
    )
      return true;
    if (!forks.has(String(node.kind()))) waiting.push(...node.namedChildren());
  }
  return false;
}

function guards(method: SgNode) {
  const found: CodeSymbol[] = [];
  for (const branch of method.findAll({ rule: { kind: "if_statement" } })) {
    const test = branch.field("condition");
    if (!test) continue;
    if (refuses(branch.field("consequence")))
      found.push(symbol(branch, "guard", `blocks if ${compact(test.text())}`));
    else if (refuses(branch.field("alternative")))
      found.push(symbol(branch, "guard", `blocks if !(${compact(test.text())})`));
  }
  for (const awaited of method.findAll({ rule: { kind: "await_expression" } })) {
    const call = awaited.find({ rule: { kind: "invocation_expression" } });
    const name = call?.field("function")?.text().split(".").at(-1);
    if (name && permission.test(name))
      found.push(symbol(awaited, "guard", `tentative authorization call ${name}`));
  }
  return found;
}

function inputs(method: SgNode) {
  const params = children(method.field("parameters"), "parameter").filter(
    (p) => !attributes(p).some((a) => ["Service", "FromServices"].includes(a.name)),
  );
  const refs = enumRefs(params);
  const created = method.findAll({ rule: { kind: "object_creation_expression" } });
  const types = [...params, ...created].map((p) => p.field("type")?.text().replace(/\?$/, "") ?? "");
  for (const text of new Set(types)) if (/^\w+(?:\.\w+)+$/.test(text)) refs.push(["type", text]);
  const names = new Set(types.map((text) => text.split(".").at(-1)));
  for (const name of names) {
    if (!name || !/^\w+$/.test(name)) continue;
    for (const kind of ["handler", "consumer", "validator", "input"]) refs.push([kind, name]);
  }
  return refs;
}

export function access(attrs: Attributes): CodeSymbol["rules"] {
  if (attrs.some((a) => a.name === "AllowAnonymous")) return [];
  const all = attrs.filter((a) => a.name === "Authorize").map((a) => a.arguments || "required");
  const named = all.filter((text) => text !== "required");
  return [...new Set(named.length ? named : all)].map((text) => ["access", "authorize", text]);
}

export function references(
  method: SgNode,
  targets: CodeSymbol[],
  attrs: Attributes,
  known: ReadonlyMap<string, string>,
) {
  const clauses = [...access(attrs), ...limits(method)];
  const checks = guards(method);
  const refs: CodeSymbol["refs"] = checks.map((g) => ["guard", g.name]);
  refs.push(...inputs(method), ...serviceCalls(method, known));
  if (attrs.some((a) => a.name === "AllowAnonymous")) refs.push(["anonymous", ""]);
  for (const item of targets) {
    item.rules.push(...clauses);
    item.refs.push(...refs);
  }
  return checks;
}

function onlyRefuses(branch: SgNode) {
  const steps =
    branch.kind() === "block" ? branch.namedChildren().filter((c) => c.kind() !== "comment") : [branch];
  const last = steps.at(-1);
  if (!last || !(refusal.test(last.text()) || /^throw\s+new\s+(?:\w+\.)*\w*Exception\b/.test(last.text())))
    return false;
  const exits = branch.findAll({
    rule: { any: [{ kind: "throw_statement" }, { kind: "return_statement" }] },
  });
  return exits.length === 1 && last.id() === exits[0]?.id();
}

function* refusals(method: SgNode) {
  for (const step of method.field("body")?.namedChildren() ?? []) {
    const condition = step.field("condition"),
      then = step.field("consequence");
    let rest: SgNode | null = step;
    if (step.kind() === "if_statement" && condition && then && onlyRefuses(then)) {
      yield condition;
      rest = step.field("alternative");
    }
    if (rest?.find({ rule: { kind: "return_statement" } })) break;
  }
}

function changed(method: SgNode) {
  const names = new Set<string>();
  for (const write of method.findAll({ rule: { kind: "assignment_expression" } })) {
    const left = write
      .field("left")
      ?.text()
      .replace(/^\(|\)$/g, "");
    for (const name of left?.split(",") ?? []) names.add(name.trim());
  }
  for (const arg of method.findAll({ rule: { kind: "argument" } })) {
    const name = /^(?:ref|out)\s+([\w.]+)/.exec(arg.text())?.[1];
    if (name) names.add(name);
  }
  for (const step of method.findAll({
    rule: { any: [{ kind: "prefix_unary_expression" }, { kind: "postfix_unary_expression" }] },
  })) {
    if (step.children().some((c) => c.text() === "++" || c.text() === "--"))
      names.add(step.namedChildren()[0]?.text() ?? "");
  }
  return names;
}

function readField(method: SgNode) {
  const inputs = new Map(
    children(method.field("parameters"), "parameter").map((p) => [
      p.field("name")?.text(),
      p.field("type")?.text() ?? "",
    ]),
  );
  const writes = changed(method);
  return (text: string) => {
    const path = text.split(".");
    const type = inputs.get(path[0]);
    if (!type || !path.every((part) => /^[\p{L}_][\p{L}\d_]*$/u.test(part))) return "";
    let key = "";
    for (const part of path) {
      key = key ? `${key}.${part}` : part;
      if (writes.has(key)) return "";
    }
    const measured = path.length > 2 || (path.length === 2 && /^(?:[Ss]tring|.*\]|.*>)\??$/s.test(type));
    const last = path.at(-1) ?? "";
    return measured && ["Count", "Length"].includes(last) ? (path.at(-2) ?? "") : last;
  };
}

function limit(text: string) {
  const date = /^new Date(?:Only|Time)\(\s*(\d{4}),\s*(\d{1,2}),\s*(\d{1,2})\s*\)$/.exec(text);
  if (date)
    return date
      .slice(1)
      .map((part) => part.padStart(2, "0"))
      .join("-");
  const number = text.replace(/^(-?)\./, (_, sign: string) => `${sign}0.`).replace(/[mMdDfFlLuU]$/, "");
  return /^-?\d{1,15}(?:\.\d{1,9})?$/.test(number) ? number : "";
}

function limitRules(test: SgNode, field: (text: string) => string, rules: CodeSymbol["rules"]) {
  const waiting: [SgNode, boolean][] = [[test, true]];
  while (waiting.length) {
    const entry = waiting.pop();
    if (!entry) break;
    const [node, refused] = entry;
    const kind = node.kind();
    if (
      kind === "parenthesized_expression" ||
      (kind === "prefix_unary_expression" && node.child(0)?.kind() === "!")
    ) {
      const inner = node.namedChildren().find((c) => c.kind() !== "comment");
      if (inner) waiting.push([inner, kind === "parenthesized_expression" ? refused : !refused]);
    } else if (kind === "binary_expression") {
      binary(node, refused, waiting, rules, field);
    } else if (!refused) {
      const call = /^Regex\.IsMatch\(\s*([\w.]+),\s*@"(\^[^"]*\$)"\s*\)$/.exec(node.text());
      const key = call?.[1] && field(call[1]);
      if (key && call?.[2]) rules.push([key, "regex", call[2]]);
    }
  }
}

function binary(
  node: SgNode,
  refused: boolean,
  waiting: [SgNode, boolean][],
  rules: CodeSymbol["rules"],
  field: (text: string) => string,
) {
  const left = node.field("left"),
    right = node.field("right"),
    op = node.field("operator")?.text();
  if (!left || !right || !op) return;
  if (op === (refused ? "||" : "&&")) waiting.push([right, refused], [left, refused]);
  else compare(rules, field, left, right, op, refused);
}

function limits(method: SgNode) {
  const rules: CodeSymbol["rules"] = [];
  const field = readField(method);
  for (const test of refusals(method)) limitRules(test, field, rules);
  return settled(rules);
}

function compare(
  rules: CodeSymbol["rules"],
  field: (text: string) => string,
  left: SgNode,
  right: SgNode,
  op: string,
  refused: boolean,
) {
  for (const reverse of [false, true]) {
    const rule = bound(op, refused, reverse);
    if (!rule) return;
    const name = field((reverse ? right : left).text());
    const value = limit((reverse ? left : right).text());
    if (name && value) {
      rules.push([name, rule, value]);
      return;
    }
  }
}
