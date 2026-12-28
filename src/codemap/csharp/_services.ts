import type { SgNode } from "@ast-grep/napi";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { children, nameOf, symbol } from "./_syntax.ts";

type Known = ReadonlyMap<string, string>;
function declared(node: SgNode, found: Map<string, string>) {
  const type = node.field("type")?.text() ?? "";
  for (const item of children(node, "variable_declarator")) {
    const resolved = /\.Get(?:Required)?Service<(.+)>\(\)$/s.exec(item.text())?.[1];
    found.set(nameOf(item), type === "var" ? (resolved ?? "") : type);
  }
}
function parameters(node: SgNode | null, found: Map<string, string>) {
  for (const item of children(node, "parameter")) found.set(nameOf(item), item.field("type")?.text() ?? "");
}

export function members(cls: SgNode): Known {
  const found = new Map<string, string>();
  for (const list of children(cls, "parameter_list")) parameters(list, found);
  const body = cls.field("body");
  for (const field of children(body, "field_declaration"))
    for (const item of children(field, "variable_declaration")) declared(item, found);
  for (const item of children(body, "property_declaration"))
    found.set(nameOf(item), item.field("type")?.text() ?? "");
  for (const item of children(body, "constructor_declaration")) {
    const given = new Map<string, string>();
    parameters(item.field("parameters"), given);
    for (const [name, type] of given) if (!found.has(name)) found.set(name, type);
  }
  return found;
}

export function serviceCalls(method: SgNode, known: Known) {
  const scope = new Map(known);
  parameters(method.field("parameters"), scope);
  for (const item of method.findAll({ rule: { kind: "variable_declaration" } })) declared(item, scope);
  const refs = new Map<string, [string, string]>();
  for (const call of method.findAll({ rule: { kind: "invocation_expression" } })) {
    const text = call.field("function")?.text().replace(/\s+/g, "") ?? "";
    const [, receiver = "this", name] = /^(?:this\.)?(?:(\w+)[?!]?\.)?(\w+)(?:<.*>)?$/.exec(text) ?? [];
    const type = receiver === "this" || receiver === "base" ? receiver : scope.get(receiver);
    if (!name || !type || !/^(?:this|base|(?:\w+\.)*[A-Z])/.test(type)) continue;
    const validated = /^IValidator<(.+)>\??$/.exec(type)?.[1];
    if (validated)
      refs.set(`validator ${validated}`, ["validator", validated.split(".").at(-1) ?? validated]);
    else refs.set(`${type}.${name}`, ["service", `${type}.${name}`]);
  }
  return [...refs.values()];
}

export function injections(root: SgNode, context: CodeSymbol["refs"]) {
  const found: CodeSymbol[] = [];
  for (const call of root.findAll({ rule: { kind: "invocation_expression" } })) {
    const text = call.text().slice(-400).replace(/\s+/g, "");
    const match =
      /\.(?:Try)?Add(?:Scoped|Transient|Singleton|HttpClient)(?:<([\w.<>]+),([\w.<>]+)>\(|\(typeof\(([\w.<>,]+)\),typeof\(([\w.<>,]+)\))/.exec(
        text,
      );
    const service = match?.[1] ?? match?.[3];
    const target = match?.[2] ?? match?.[4];
    if (!service || !target) continue;
    found.push(symbol(call, "injection", target, { owner: service, refs: context }));
  }
  return found;
}
