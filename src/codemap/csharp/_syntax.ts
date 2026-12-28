import type { SgNode } from "@ast-grep/napi";
import * as v from "valibot";
import { codeSymbol } from "../../core/models.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";

export function children(node: SgNode | null, kind: string) {
  return node?.namedChildren().filter((c) => c.kind() === kind) ?? [];
}

export function nameOf(node: SgNode) {
  return node.field("name")?.text() ?? "";
}

export function symbol(
  node: SgNode,
  kind: string,
  name: string,
  extra: Partial<CodeSymbol> = {},
): CodeSymbol {
  return v.parse(codeSymbol, {
    kind,
    name,
    line: node.range().start.line + 1,
    end_line: node.range().end.line + 1,
    ...extra,
  });
}

export function hasModifier(node: SgNode, modifier: string) {
  return children(node, "modifier").some((c) => c.text() === modifier);
}

function attribute(node: SgNode) {
  const args = children(node, "attribute_argument_list")[0];
  const given: string[] = [];
  const named = new Map<string, string>();
  for (const arg of children(args ?? null, "attribute_argument")) {
    const value = arg.namedChildren().at(-1)?.text() ?? "";
    if (nameOf(arg) && arg.children().some((c) => c.kind() === "=")) named.set(nameOf(arg), value);
    else given.push(value);
  }
  const name =
    nameOf(node)
      .split(".")
      .at(-1)
      ?.replace(/Attribute$/, "") ?? "";
  const literal = /^@?"([^"]*)"$/.exec(given[0] ?? "")?.[1];
  return { name, given, named, literal, arguments: args?.text().slice(1, -1) };
}

export function attributes(node: SgNode) {
  return children(node, "attribute_list").flatMap((list) => children(list, "attribute").map(attribute));
}
export type Attributes = ReturnType<typeof attributes>;

export function compact(text: string) {
  return text.trim().replace(/\s+/g, " ");
}
