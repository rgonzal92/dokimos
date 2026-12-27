import { createHash } from "node:crypto";
import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import csharp from "@ast-grep/lang-csharp";
import type { SgNode } from "@ast-grep/napi";
import * as v from "valibot";
import { codeSymbol } from "../../core/models.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";

type Parser = typeof import("@ast-grep/napi");
let loaded: Parser | undefined;
const pins = new Map([
  [
    "linux-x64",
    {
      grammar: "02c2e104a464509ab9f7b139da110a8c26a77468c22f5137679e329260dc8a39",
      napi: "3777aacb4dd17b58685796fbb8ba4fc455b56fa179d24298783dca235759c0e7",
    },
  ],
  [
    "linux-arm64",
    {
      grammar: "ca4f1f7d28e2313f0614e9090dd59380209ed3c7ae7350f09d20b95763d9677c",
      napi: "28ad21670eaafcf7b7dcfa1de1fdb2e956f8a680bac26e3e03b22ba6a7fd5904",
    },
  ],
]);

function verified(path: string, digest: string) {
  const info = lstatSync(path, { throwIfNoEntry: false });
  return (
    info?.isFile() &&
    info.nlink === 1 &&
    info.size <= 12 * 1024 * 1024 &&
    realpathSync(path) === path &&
    createHash("sha256").update(readFileSync(path)).digest("hex") === digest
  );
}

function load(): Parser {
  const platform = `${process.platform}-${process.arch}`;
  const pin = pins.get(platform);
  const native = resolve(
    import.meta.dirname,
    "../../../node_modules/@ast-grep",
    `napi-${platform}-gnu/ast-grep-napi.${platform}-gnu.node`,
  );
  if (!pin || !verified(native, pin.napi) || !verified(csharp.libraryPath, pin.grammar))
    throw new Error("Cannot verify the C# parser. Check the installed Dokimos release.");
  const parser: Parser = createRequire(import.meta.url)(native);
  parser.registerDynamicLanguage({ csharp });
  return parser;
}

export function parse(source: string): SgNode {
  loaded ??= load();
  return loaded.parse("csharp", source.replace(/^\uFEFF/, "")).root();
}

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
