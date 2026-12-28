import type { SgNode } from "@ast-grep/napi";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { parse } from "../_parser.ts";
import { references } from "./_guards.ts";
import { declaration, enums } from "./_inputs.ts";
import { bindCsharp, registrations, resolver, typeHeader } from "./_roots.ts";
import { endpoints, separateVerbs } from "./_routes.ts";
import { type Attributes, attributes, children, hasModifier, nameOf } from "./_syntax.ts";

export { bindCsharp };

function members(cls: SgNode, parents: Attributes, method: SgNode, item: CodeSymbol | undefined) {
  const attrs = attributes(method);
  const visible =
    hasModifier(method, "public") &&
    !attrs.some((a) => ["NonAction", "GraphQLIgnore", "GraphQLNonAction"].includes(a.name));
  const targets = visible ? endpoints(method, nameOf(cls).replace(/Controller$/, ""), parents, attrs) : [];
  const candidate = visible && !targets.length;
  if (candidate) targets.push(resolver(method, attrs, nameOf(cls)));
  const owners = targets.length ? targets : item && item.kind !== "input" ? [item] : [];
  if (!owners.length) return [];
  const checks = references(method, owners, [...parents, ...attrs]);
  if (candidate) for (const check of checks) check.kind = "csharp-guard";
  return [...targets, ...checks];
}

export function extractCsharp(source: string, path: string, raw = false): CodeSymbol[] {
  const root = parse(source, "csharp");
  const types = root.findAll({
    rule: { any: [{ kind: "class_declaration" }, { kind: "record_declaration" }] },
  });
  const scope = root.find({ rule: { kind: "file_scoped_namespace_declaration" } });
  const prefix = scope ? nameOf(scope) : "";
  const symbols = registrations(root);
  for (const cls of types) {
    const attrs = attributes(cls);
    symbols.push(typeHeader(cls, prefix, attrs));
    const item = declaration(cls);
    if (item) symbols.push(item);
    for (const method of children(cls.field("body"), "method_declaration"))
      symbols.push(...members(cls, attrs, method, item));
  }
  symbols.push(...enums(root));
  separateVerbs(symbols);
  if (!raw) bindCsharp(new Map([[path, symbols]]));
  return symbols;
}

export { enrichScip } from "./_scip.ts";
