import type { SgNode } from "@ast-grep/napi";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { references } from "./_guards.ts";
import { children, nameOf, symbol } from "./_syntax.ts";

export function fields(cls: SgNode, known: ReadonlyMap<string, string>) {
  const root = /(Query|Mutation|Subscription)$/.exec(nameOf(cls).replace(/Type$/, ""))?.[1];
  const bases = children(cls, "base_list")[0]?.text() ?? "";
  if (!root || !/\bObjectGraphType\b/.test(bases)) return [];
  const found: CodeSymbol[] = [];
  for (const statement of cls.findAll({ rule: { kind: "expression_statement" } })) {
    const name = /^(?:this\.)?Field(?:Async)?(?:<[^;"]*?>)?\(\s*(?:name:\s*)?"(\w+)"/.exec(
      statement.text(),
    )?.[1];
    if (!name) continue;
    const item = symbol(statement, "resolver", name, {
      owner: nameOf(cls),
      aliases: [name],
      category: root.toLowerCase(),
      method: name,
    });
    found.push(item, ...references(statement, [item], [], known));
  }
  return found;
}
