import type { SgNode } from "@ast-grep/napi";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { attributes, children, compact, nameOf, symbol } from "./_syntax.ts";

function annotations(field: SgNode) {
  const rules: CodeSymbol["rules"] = [];
  const key = nameOf(field);
  for (const { name, given, named, literal } of attributes(field)) {
    const [value, bound] = given;
    if (name === "Required") rules.push([key, "required", ""]);
    if (name === "RegularExpression" && literal !== undefined) rules.push([key, "regex", literal]);
    if (name === "Range" && value && bound && given.length === 2) {
      rules.push(
        [key, named.get("MinimumIsExclusive") === "true" ? "GreaterThan" : "min", value],
        [key, named.get("MaximumIsExclusive") === "true" ? "LessThan" : "max", bound],
      );
    }
    if (name === "MinLength" && value) rules.push([key, "min", value]);
    if ((name === "StringLength" || name === "MaxLength") && value) rules.push([key, "max", value]);
    const low = named.get("MinimumLength");
    if (low) rules.push([key, "min", low]);
  }
  return rules;
}

export function enumRefs(fields: SgNode[]): CodeSymbol["refs"] {
  const names = fields.flatMap(
    (f) =>
      f
        .field("type")
        ?.text()
        .match(/\b[A-Z]\w*/g) ?? [],
  );
  return [...new Set(names)].sort().map((name) => ["enum", name]);
}

export function declaration(cls: SgNode) {
  const service = serviceFor(cls);
  const positional = children(cls, "parameter_list").flatMap((params) => children(params, "parameter"));
  const fields = [...children(cls.field("body"), "property_declaration"), ...positional];
  const rules = fields.flatMap(annotations);
  const refs = enumRefs(fields);
  if (!rules.length && (!refs.length || service) && cls.kind() !== "record_declaration") return service;
  const item = service ?? symbol(cls, "input", nameOf(cls));
  item.rules.push(...rules);
  item.refs.push(...refs);
  item.parameters = positional.map(nameOf);
  return item;
}

export function enums(root: SgNode) {
  const symbols: CodeSymbol[] = [];
  for (const item of root.findAll({ rule: { kind: "enum_declaration" } })) {
    const name = nameOf(item);
    const names = children(item.field("body"), "enum_member_declaration").map(nameOf).filter(Boolean);
    if (name && names.length > 1)
      symbols.push(symbol(item, "enum", name, { rules: [[name, "enum", names.join("|")]] }));
  }
  return symbols;
}

const validators = new Map([
  ["NotNull", "required"],
  ["NotEmpty", "required"],
  ["MinimumLength", "min"],
  ["MaximumLength", "max"],
  ["Matches", "regex"],
  ["GreaterThanOrEqualTo", "min"],
  ["LessThanOrEqualTo", "max"],
  ["Must", "must"],
  ["When", "when"],
]);

function chain(statement: SgNode, field: string) {
  const rules: CodeSymbol["rules"] = [];
  let call = statement.namedChildren()[0] ?? null;
  while (call?.kind() === "invocation_expression") {
    const fn = call.field("function");
    if (fn?.kind() !== "member_access_expression") break;
    const name = nameOf(fn);
    const value = compact(call.field("arguments")?.text().slice(1, -1) ?? "");
    rules.push([field, validators.get(name) ?? name, value.replace(/^@?"([^"]*)"$/, "$1")]);
    call = fn.field("expression");
  }
  return rules.reverse();
}

function validation(cls: SgNode) {
  const rules: CodeSymbol["rules"] = [];
  for (const call of cls.findAll({ rule: { kind: "expression_statement" } })) {
    const match = /^RuleFor(?:Each)?\s*\(\s*(\w+)\s*=>\s*\1(?:\.([\w.]+))?\s*\)/.exec(call.text());
    if (!match) continue;
    const field = match[2] ?? "(object)";
    rules.push(...chain(call, field));
    for (const parent of call.ancestors()) {
      if (parent.id() === cls.id()) break;
      if (parent.field("function")?.text() !== "When") continue;
      const when = children(parent.field("arguments"), "argument")[0];
      if (when) rules.push([field, "when", compact(when.text())]);
    }
  }
  return rules;
}

function serviceFor(cls: SgNode) {
  const name = nameOf(cls);
  const bases = children(cls, "base_list")[0]?.text() ?? "";
  const parent = /\b(AbstractValidator|\w*(?:Handler|Consumer)\w*)\s*<\s*([\w.]+)/.exec(bases);
  const role = parent?.[1];
  const request = parent?.[2]?.split(".").at(-1) ?? name.replace(/Validator$/, "");
  const aliases = [request];
  const refs: CodeSymbol["refs"] = [["request", parent?.[2] ?? request]];
  if (role === "IRequestHandler" || role === "INotificationHandler")
    return symbol(cls, "handler", name, { aliases, refs: [...refs, ["validator", request]] });
  if (role && role !== "AbstractValidator") return symbol(cls, "consumer", name, { aliases, refs });
  if (/\b(?:BackgroundService|IHostedService|I(?:Scheduled)?Job)\b/.test(bases))
    return symbol(cls, "worker", name);
  if (role || name.endsWith("Validator"))
    return symbol(cls, "validator", name, { aliases, refs, rules: validation(cls) });
}
