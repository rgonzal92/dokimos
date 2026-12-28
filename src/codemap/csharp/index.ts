import type { SgNode } from "@ast-grep/napi";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { parse } from "../_parser.ts";
import { fields } from "./_graphql.ts";
import { references } from "./_guards.ts";
import { declaration, enums } from "./_inputs.ts";
import { bindCsharp, registrations, resolver, typeHeader, usings } from "./_roots.ts";
import { endpoints, separateVerbs } from "./_routes.ts";
import { members as injected, injections } from "./_services.ts";
import { type Attributes, attributes, children, hasModifier, nameOf } from "./_syntax.ts";

export { bindCsharp };

type Known = ReadonlyMap<string, string>;
function members(cls: SgNode, parents: Attributes, known: Known, method: SgNode, item?: CodeSymbol) {
  const attrs = attributes(method);
  const visible =
    hasModifier(method, "public") &&
    !attrs.some((a) => ["NonAction", "GraphQLIgnore", "GraphQLNonAction"].includes(a.name));
  const service = item && item.kind !== "input" ? item : undefined;
  const targets = visible ? endpoints(method, nameOf(cls).replace(/Controller$/, ""), parents, attrs) : [];
  const candidate = !targets.length && (visible || !service);
  if (candidate) {
    const found = resolver(method, attrs, nameOf(cls));
    if (!visible) Object.assign(found, { kind: "csharp-method", category: "private" });
    if (hasModifier(method, "abstract")) found.refs.push(["abstract", ""]);
    targets.push(found);
  }
  const checks = references(
    method,
    targets.length ? targets : service ? [service] : [],
    [...parents, ...attrs],
    known,
  );
  if (candidate) for (const check of checks) check.kind = "csharp-guard";
  return [...targets, ...checks];
}

export function extractCsharp(source: string, path: string, raw = false): CodeSymbol[] {
  const root = parse(source, "csharp");
  const types = root.findAll({
    rule: {
      any: ["class_declaration", "record_declaration", "interface_declaration"].map((kind) => ({ kind })),
    },
  });
  const scope = root.find({ rule: { kind: "file_scoped_namespace_declaration" } });
  const prefix = scope ? nameOf(scope) : "";
  const context = usings(root);
  const symbols = [...registrations(root), ...injections(root, context)];
  for (const cls of types) {
    const attrs = attributes(cls);
    symbols.push(typeHeader(cls, prefix, attrs, context));
    if (cls.kind() === "interface_declaration") continue;
    const known = injected(cls);
    const item = declaration(cls);
    if (item) symbols.push(item);
    for (const method of children(cls.field("body"), "method_declaration"))
      symbols.push(...members(cls, attrs, known, method, item));
    symbols.push(...fields(cls, known));
  }
  symbols.push(...enums(root));
  separateVerbs(symbols);
  if (!raw) bindCsharp(new Map([[path, symbols]]));
  return symbols;
}

export { enrichScip } from "./_scip.ts";
